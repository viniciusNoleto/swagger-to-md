#!/usr/bin/env python3
"""
parse.py — Pre-process a raw Swagger/OpenAPI spec for the swagger-to-md skill.

Reads SWAGGER_SPEC_INPUT (default: /tmp/swagger_spec_raw), normalises JSON/YAML,
resolves $refs, and writes a compact SWAGGER_SPEC_OUTPUT (default: /tmp/swagger_spec_parsed.json)
that Claude can read with far fewer tokens.

Flags:
  --install-missing [yes|no|ask]   control pyyaml auto-install (default: ask)
  --no-install-missing             skip install, equivalent to --install-missing no

Env vars:
  SWAGGER_SPEC_INPUT    override input path  (default: /tmp/swagger_spec_raw)
  SWAGGER_SPEC_OUTPUT   override output path (default: /tmp/swagger_spec_parsed.json)
  SWAGGER_INSTALL_MISSING  yes|no|ask, overridden by CLI flags above
"""

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

INPUT = Path(os.environ.get("SWAGGER_SPEC_INPUT", "/tmp/swagger_spec_raw"))
OUTPUT = Path(os.environ.get("SWAGGER_SPEC_OUTPUT", "/tmp/swagger_spec_parsed.json"))

WORDS_PER_TOKEN = 0.75


# ---------------------------------------------------------------------------
# Token estimation
# ---------------------------------------------------------------------------

def estimate_tokens(text: str) -> int:
    return int(len(text.split()) / WORDS_PER_TOKEN)


# ---------------------------------------------------------------------------
# Dependency management (pyyaml)
# ---------------------------------------------------------------------------

def python_module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def install_python_packages(packages: list) -> bool:
    if not packages:
        return True
    print(f"Installing missing Python package(s): {', '.join(packages)}")
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", *packages],
            text=True,
            timeout=120,
        )
    except Exception as exc:
        print(f"Package installation failed: {exc}", file=sys.stderr)
        return False
    importlib.invalidate_caches()
    return result.returncode == 0


def normalize_install_mode(argv: list) -> str:
    mode = os.environ.get("SWAGGER_INSTALL_MISSING", "ask").lower()
    if "--no-install-missing" in argv:
        return "no"
    if "--install-missing" in argv:
        idx = argv.index("--install-missing")
        if idx + 1 < len(argv) and not argv[idx + 1].startswith("--"):
            mode = argv[idx + 1].lower()
        else:
            mode = "yes"
    if mode in {"1", "true", "y", "yes", "install"}:
        return "yes"
    if mode in {"0", "false", "n", "no", "skip"}:
        return "no"
    return "ask"


def ensure_yaml_available(install_mode: str) -> bool:
    if python_module_available("yaml"):
        return True

    print("YAML parsing requires pyyaml (not installed).")

    should_install = False
    if install_mode == "yes":
        should_install = True
    elif install_mode == "ask" and sys.stdin.isatty():
        answer = input("Install pyyaml now? y=install, n=skip: ").strip().lower()
        should_install = answer in {"y", "yes", "install"}
    else:
        print("Non-interactive mode or install disabled; YAML specs cannot be parsed.", file=sys.stderr)

    if not should_install:
        return False

    if install_python_packages(["pyyaml"]):
        if python_module_available("yaml"):
            print("pyyaml installed successfully.")
            return True
        print("pyyaml installation incomplete.", file=sys.stderr)
    else:
        print("pyyaml installation failed.", file=sys.stderr)

    return False


# ---------------------------------------------------------------------------
# Spec loading
# ---------------------------------------------------------------------------

def load_spec(path, install_mode):
    raw = path.read_text(encoding="utf-8")
    try:
        return json.loads(raw), "JSON", raw
    except json.JSONDecodeError:
        pass

    has_yaml = ensure_yaml_available(install_mode)
    if has_yaml:
        import yaml
        try:
            return yaml.safe_load(raw), "YAML", raw
        except yaml.YAMLError:
            pass

    print("ERROR: Could not parse spec as JSON or YAML", file=sys.stderr)
    if not has_yaml:
        print("  Hint: pip install pyyaml", file=sys.stderr)
    sys.exit(1)


# ---------------------------------------------------------------------------
# Spec processing
# ---------------------------------------------------------------------------

def resolve_ref(spec, ref):
    if not isinstance(ref, str) or not ref.startswith("#/"):
        return {}
    parts = ref[2:].split("/")
    obj = spec
    for part in parts:
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(obj, dict):
            return {}
        obj = obj.get(part, {})
    return obj or {}


def simplify_schema(spec, schema, depth=0):
    if not isinstance(schema, dict):
        return "any"
    if "$ref" in schema:
        if depth < 2:
            return simplify_schema(spec, resolve_ref(spec, schema["$ref"]), depth + 1)
        return schema["$ref"].split("/")[-1]
    t = schema.get("type", "")
    fmt = schema.get("format", "")
    if t == "array":
        return f"array[{simplify_schema(spec, schema.get('items', {}), depth + 1)}]"
    if t == "object" or "properties" in schema:
        props = schema.get("properties", {})
        if not props:
            return "object"
        result = {k: simplify_schema(spec, v, depth + 1) for k, v in list(props.items())[:8]}
        if len(props) > 8:
            result["..."] = f"{len(props) - 8} more"
        return result
    if fmt:
        return f"{t}({fmt})" if t else fmt
    return t or "any"


def get_example(spec, schema, depth=0):
    if not isinstance(schema, dict):
        return None
    if "example" in schema:
        return schema["example"]
    if "$ref" in schema:
        if depth < 2:
            return get_example(spec, resolve_ref(spec, schema["$ref"]), depth + 1)
        return {"$ref": schema["$ref"].split("/")[-1]}
    t = schema.get("type", "")
    if t == "array":
        ex = get_example(spec, schema.get("items", {}), depth + 1)
        return [ex] if ex is not None else []
    if t == "object" or "properties" in schema:
        props = schema.get("properties", {})
        return {k: get_example(spec, v, depth + 1) or f"<{v.get('type', 'any')}>" for k, v in list(props.items())[:8]}
    return {"string": "string", "integer": 0, "number": 0.0, "boolean": True}.get(t)


def extract_params(spec, operation, path_item):
    seen = set()
    all_params = list(operation.get("parameters", []))
    for p in path_item.get("parameters", []):
        key = (p.get("name", ""), p.get("in", ""))
        if key not in seen:
            all_params.append(p)

    result = []
    for p in all_params:
        if "$ref" in p:
            p = resolve_ref(spec, p["$ref"])
        in_ = p.get("in", "")
        if in_ in ("body", "formData"):
            continue
        key = (p.get("name", ""), in_)
        if key in seen:
            continue
        seen.add(key)
        schema = p.get("schema", {})
        result.append({
            "name": p.get("name", ""),
            "in": in_,
            "type": simplify_schema(spec, schema) if schema else p.get("type", "string"),
            "required": p.get("required", in_ == "path"),
            "description": p.get("description", ""),
        })
    return result


def extract_request_body_oas3(spec, operation):
    rb = operation.get("requestBody", {})
    if not rb:
        return None
    if "$ref" in rb:
        rb = resolve_ref(spec, rb["$ref"])
    required = rb.get("required", False)
    for mt in ["application/json", "application/x-www-form-urlencoded", "multipart/form-data"]:
        mc = rb.get("content", {}).get(mt)
        if mc:
            return {"required": required, "media_type": mt, "example": mc.get("example") or get_example(spec, mc.get("schema", {}))}
    for mt, mc in rb.get("content", {}).items():
        return {"required": required, "media_type": mt, "example": mc.get("example") or get_example(spec, mc.get("schema", {}))}
    return None


def extract_request_body_swagger2(spec, operation):
    body = next((p for p in operation.get("parameters", []) if p.get("in") == "body"), None)
    if body:
        return {"required": body.get("required", False), "media_type": "application/json", "example": get_example(spec, body.get("schema", {}))}
    form = [p for p in operation.get("parameters", []) if p.get("in") == "formData"]
    if form:
        return {"required": False, "media_type": "multipart/form-data", "example": {p.get("name", ""): p.get("type", "string") for p in form}}
    return None


def extract_responses(spec, operation, max_props):
    result = {}
    for code, resp in operation.get("responses", {}).items():
        if "$ref" in resp:
            resp = resolve_ref(spec, resp["$ref"])
        description = resp.get("description", "")
        example = None

        for mt in ["application/json", "*/*"]:
            mc = resp.get("content", {}).get(mt)
            if mc:
                raw = mc.get("example") or get_example(spec, mc.get("schema", {}))
                example = _trim(raw, max_props)
                break

        if example is None and "schema" in resp:
            example = _trim(get_example(spec, resp["schema"]), max_props)

        result[str(code)] = {"description": description, "example": example}
    return result


def _trim(value, max_props):
    if not isinstance(value, dict):
        return value
    keys = list(value.keys())
    trimmed = {k: value[k] for k in keys[:max_props]}
    if len(keys) > max_props:
        trimmed["..."] = f"{len(keys) - max_props} more"
    return trimmed


def get_base_url(spec):
    servers = spec.get("servers", [])
    if servers:
        return servers[0].get("url", "")
    scheme = (spec.get("schemes") or ["https"])[0]
    host = spec.get("host", "")
    base_path = spec.get("basePath", "")
    return f"{scheme}://{host}{base_path}" if host else base_path or "/"


def get_security_schemes(spec):
    schemes = (spec.get("components") or {}).get("securitySchemes") or spec.get("securityDefinitions") or {}
    result = {}
    for name, s in schemes.items():
        if "$ref" in s:
            s = resolve_ref(spec, s["$ref"])
        result[name] = {k: s.get(k, "") for k in ("type", "in", "scheme", "bearerFormat", "flow", "description")}
    return result


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    install_mode = normalize_install_mode(sys.argv)

    spec, fmt, raw_text = load_spec(INPUT, install_mode)

    spec_tokens = estimate_tokens(raw_text)

    oas_version = spec.get("openapi") or spec.get("swagger") or "unknown"
    info = spec.get("info", {})
    paths = spec.get("paths", {})
    route_count = len(paths)
    is_large_api = route_count > 50
    max_props = 4 if is_large_api else 8

    tag_order = [t["name"] for t in spec.get("tags", []) if isinstance(t, dict) and "name" in t]
    tag_descriptions = {t["name"]: t.get("description", "") for t in spec.get("tags", []) if isinstance(t, dict)}

    method_counts = {}
    seen_tags = []
    endpoints = []

    for path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        if "$ref" in path_item:
            path_item = resolve_ref(spec, path_item["$ref"])

        for method in ("get", "post", "put", "patch", "delete", "options", "head"):
            op = path_item.get(method)
            if not op:
                continue
            if "$ref" in op:
                op = resolve_ref(spec, op["$ref"])

            method_counts[method.upper()] = method_counts.get(method.upper(), 0) + 1
            tags = op.get("tags") or ["General"]
            for tag in tags:
                if tag not in seen_tags:
                    seen_tags.append(tag)

            rb = extract_request_body_swagger2(spec, op) if str(oas_version).startswith("2") else extract_request_body_oas3(spec, op)

            endpoints.append({
                "path": path,
                "method": method.upper(),
                "tags": tags,
                "summary": op.get("summary", ""),
                "description": op.get("description", ""),
                "operationId": op.get("operationId", ""),
                "deprecated": op.get("deprecated", False),
                "parameters": extract_params(spec, op, path_item),
                "requestBody": rb,
                "responses": extract_responses(spec, op, max_props),
            })

    sorted_tags = tag_order + [t for t in seen_tags if t not in tag_order]

    output = {
        "format": fmt,
        "oas_version": oas_version,
        "title": info.get("title", "API Documentation"),
        "version": info.get("version", ""),
        "description": info.get("description", ""),
        "contact": info.get("contact", {}),
        "license": info.get("license", {}),
        "base_url": get_base_url(spec),
        "route_count": route_count,
        "is_large_api": is_large_api,
        "method_counts": method_counts,
        "tags": sorted_tags,
        "tag_descriptions": tag_descriptions,
        "security_schemes": get_security_schemes(spec),
        "spec_chars": len(raw_text),
        "spec_words": len(raw_text.split()),
        "estimated_tokens": spec_tokens,
        "estimated_tokens_human": f"~{spec_tokens // 1000}K" if spec_tokens >= 1000 else f"~{spec_tokens}",
        "endpoints": endpoints,
    }

    OUTPUT.write_text(json.dumps(output, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"FORMAT:{fmt}")
    print(f"OAS_VERSION:{oas_version}")
    print(f"TITLE:{output['title']}")
    print(f"VERSION:{output['version']}")
    print(f"BASE_URL:{output['base_url']}")
    print(f"ROUTES:{route_count}")
    print(f"LARGE_API:{is_large_api}")
    print(f"METHODS:{json.dumps(method_counts)}")
    print(f"TAGS:{','.join(sorted_tags)}")
    print(f"SECURITY:{','.join(output['security_schemes'].keys())}")
    print(f"SPEC_TOKENS:{spec_tokens}")
    print(f"OUTPUT:{OUTPUT}")


if __name__ == "__main__":
    main()
