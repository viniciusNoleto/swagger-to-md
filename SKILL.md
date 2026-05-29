---
name: swagger-to-md
description: "Converts a public Swagger/OpenAPI JSON or YAML spec (via URL) into structured Markdown documentation. Use when you want to generate API docs from a Swagger URL, create an OpenAPI reference guide, or document REST API endpoints. Supports OpenAPI 3.x and Swagger 2.0."
compatibility: "Claude Code skill directories (~/.claude/skills)"
license: MIT
allowed-tools:
  - Bash
  - Write
  - Read
argument-hint: "[swagger-url] [output-path]"
---

# Swagger to Markdown

Fetch any public OpenAPI/Swagger spec and turn it into clean, readable Markdown documentation.

## Step 0 — Parse arguments

The invocation may carry up to two arguments:
- `SWAGGER_URL` — first argument, the public URL to the spec (JSON or YAML)
- `OUTPUT_PATH` — second argument, where to write the `.md` file

If neither is provided (bare `/swagger-to-md`), start at Step 1.  
If only `SWAGGER_URL` is provided, skip to Step 2.  
If both are provided, skip to Step 3.

---

## Step 1 — Ask for the URL

If `SWAGGER_URL` is empty, ask the user:

> "What is the public URL to the Swagger/OpenAPI spec?  
> Example: `https://petstore.swagger.io/v2/swagger.json`"

Wait for the answer before continuing.

---

## Step 2 — Validate the URL

The URL must start with `http://` or `https://`. If it does not, print:

> "The URL must be a public HTTP or HTTPS address.  
> Example: `https://petstore.swagger.io/v2/swagger.json`"

And go back to Step 1.

---

## Step 3 — Fetch the spec

```bash
curl -s -L -f \
  -H "Accept: application/json, application/yaml, text/yaml, */*" \
  "<SWAGGER_URL>" \
  -o /tmp/swagger_spec_raw
echo "EXIT:$?"
echo "BYTES:$(wc -c < /tmp/swagger_spec_raw)"
```

If `EXIT` is non-zero, stop with:
> "Could not fetch the spec from `<SWAGGER_URL>`. Check that the URL is public and returns a valid OpenAPI/Swagger document."

---

## Step 3.5 — Validate content type

Before parsing, confirm the fetched content is a supported OpenAPI/Swagger format.

```bash
head -c 500 /tmp/swagger_spec_raw | grep -qi '<!doctype\|<html' && echo "IS_HTML:true" || echo "IS_HTML:false"
```

If `IS_HTML` is `true`, delete the temp file and stop with:

> "The URL `<SWAGGER_URL>` returned an HTML page instead of an OpenAPI/Swagger specification file.
>
> This skill only accepts the following formats:
> - **JSON** — `application/json` (`.json`)
> - **YAML** — `text/yaml` / `application/yaml` (`.yaml`, `.yml`)
>
> Please contact the maintainer of the API to obtain the direct URL to the spec file (e.g. `swagger.json`, `openapi.yaml`), then try again."

```bash
rm -f /tmp/swagger_spec_raw
```

---

## Step 4 — Parse the spec

Run the parse script to normalise, resolve `$ref`s, and extract all relevant data into a compact JSON:

```bash
PYTHON=$(command -v python3 || command -v python || echo "")
if [ -n "$PYTHON" ]; then
  "$PYTHON" ~/.claude/skills/swagger-to-md/scripts/parse.py --install-missing ask
fi
echo "PARSE_EXIT:$?"
```

The script reads `SWAGGER_SPEC_INPUT` (default: `/tmp/swagger_spec_raw`), writes `SWAGGER_SPEC_OUTPUT` (default: `/tmp/swagger_spec_parsed.json`), and prints one `KEY:value` line per field.

**YAML specs require `pyyaml`.** When `--install-missing ask` is set and the terminal is interactive, the script prompts to install it automatically. Use `--install-missing yes` to install without prompting, or `--no-install-missing` to skip and fail. The env var `SWAGGER_INSTALL_MISSING=yes|no|ask` sets the default.

If `PARSE_EXIT` is non-zero or the script is not found, fall back to reading `/tmp/swagger_spec_raw` directly and extracting the same fields manually.

On success, read the parsed file:

```
Read /tmp/swagger_spec_parsed.json
```

The file contains all fields you need for documentation generation:
- `format`, `oas_version`, `title`, `version`, `description`, `base_url`
- `contact`, `license`, `security_schemes`
- `route_count`, `is_large_api`, `method_counts`, `tags`, `tag_descriptions`
- `spec_chars`, `spec_words`, `estimated_tokens`, `estimated_tokens_human` — raw spec size
- `endpoints[]` — every endpoint with `path`, `method`, `tags`, `summary`, `description`, `deprecated`, `parameters[]`, `requestBody`, `responses{}`

**Do not read `/tmp/swagger_spec_raw`** — the parsed file has everything you need.

---

## Step 5 — Ask for the output path (if not provided)

If `OUTPUT_PATH` was not provided as an argument, generate a slug from the API title:

```bash
echo "<TITLE_FROM_METADATA>" \
  | tr '[:upper:]' '[:lower:]' \
  | sed 's/[^a-z0-9]/-/g' \
  | sed 's/-\+/-/g' \
  | sed 's/^-\|-$//g'
```

Then ask the user:
> "Where should I save the documentation?  
> Default: `./<slug>.md`  
> Press Enter to use the default or type a different path."

If the user presses Enter or provides an empty answer, use `./<slug>.md`.

---

## Step 6 — Generate the Markdown documentation

Using the data from `/tmp/swagger_spec_parsed.json` read in Step 4, generate a Markdown document with the structure below. **Never** fabricate descriptions, parameter names, or types.

### Output structure

```markdown
# {info.title}

{info.description — omit section if empty}

| | |
|---|---|
| **Version** | {info.version} |
| **Base URL** | {base URL — from servers[0].url for OAS3, or scheme://host/basePath for Swagger 2} |
| **Format** | OpenAPI {version} / Swagger 2.0 |

{if info.contact or info.license exist, add a Contact / License row}

---

## Authentication

{For each security scheme in securityDefinitions / components.securitySchemes:}

### {scheme name}

- **Type**: {type}
- **{Flow/In/Scheme}**: {value}
- {description if present}

{If no security schemes: "This API does not define authentication schemes."}

---

## {Tag Name or "General" for untagged routes}

{tag description from the global tags array, if available}

---

### {METHOD} `{/path}`

{summary — bold if important, omit if identical to operationId}

{description — render as paragraph; omit if empty}

{if deprecated: > ⚠️ **Deprecated** — this endpoint may be removed in future versions.}

{if parameters exist:}
#### Parameters

| Name | Location | Type | Required | Description |
|------|----------|------|----------|-------------|
| {name} | path/query/header/cookie | {type or schema.$ref simplified} | Yes/No | {description} |

{if requestBody exists (OAS3) or body/formData params exist (Swagger 2):}
#### Request Body (*required* or *optional*)

```json
{Show the example if present; otherwise show a minimal schema example derived from the schema properties. Truncate to the first 8 properties if the object is large, adding "// ... N more properties" at the end.}
```

#### Responses

{For each response status code:}
##### {status code}

{If the response has a description and no body schema: render the description as plain text.}
{If the response has a body schema or example: render a JSON block. For success responses (200/201), max 8 properties; for large APIs (>50 routes), max 4 properties.}

```json
{example or schema-derived example}
```

---
```

### Generation rules

1. **Every route is documented** — never skip endpoints, even if they have no description.
2. **Group by tag** — routes with multiple tags appear under their first tag. Untagged routes go under "General".
3. **Preserve the spec's ordering** — tags in the order they appear in the global `tags` array (if present), then routes in their path order within each tag.
4. **HTTP methods are uppercase** — `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `OPTIONS`, `HEAD`.
5. **Anchor IDs** are lowercase, spaces and slashes replaced by hyphens. Method prefix: `get-users`, `post-users-id`.
6. **$ref resolution** — inline simple `$ref` types (e.g., `#/components/schemas/User` → `User object`). Do not expand deeply nested schemas.
7. **Examples over schemas** — prefer `example` / `examples` values from the spec when available.
8. **No fabrication** — if a field has no description, leave it blank in the table; do not invent one.
9. **Deprecated endpoints** get the warning callout.
10. **Large APIs (> 50 routes)** — keep per-endpoint response examples concise (4 properties max).

---

## Step 7 — Write the file

Write the generated Markdown to `OUTPUT_PATH`.

```bash
echo "WRITTEN:$(wc -l < "<OUTPUT_PATH>") lines"
```

Report to the user:
> "Documentation saved to `<OUTPUT_PATH>`"  
> "{N} endpoints across {M} tag group(s) — {lines} lines"

---

## Step 8 — Cleanup

```bash
rm -f /tmp/swagger_spec_raw /tmp/swagger_spec_parsed.json
```

---

## Supported Formats

| Format | Extension | Notes |
|--------|-----------|-------|
| OpenAPI 3.0.x | `.json`, `.yaml`, `.yml` | Full support |
| OpenAPI 3.1.x | `.json`, `.yaml`, `.yml` | Full support |
| Swagger 2.0 | `.json`, `.yaml`, `.yml` | Full support |
