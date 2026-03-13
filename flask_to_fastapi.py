#!/usr/bin/env python3
"""
Flask to FastAPI Converter
==========================
Converts a Flask application file to a FastAPI equivalent.
Supports both single-file output and modularized project output.

Usage:
    # Single-file conversion (default)
    python flask_to_fastapi.py app.py

    # Modularized multi-file project
    python flask_to_fastapi.py app.py --modularize

    # Modularized with custom output directory
    python flask_to_fastapi.py app.py --modularize -o my_project/

    # Dry-run (preview to stdout)
    python flask_to_fastapi.py app.py --modularize --dry-run

Modularized output structure:
    output_dir/
    ├── main.py              # App factory, middleware registration, startup
    ├── config.py            # Settings and configuration
    ├── dependencies.py      # Shared dependencies (db sessions, auth, etc.)
    ├── models/
    │   ├── __init__.py
    │   └── schemas.py       # Pydantic models extracted from the source
    ├── routers/
    │   ├── __init__.py
    │   ├── auth.py          # Routes grouped by URL prefix
    │   ├── users.py
    │   └── ...
    ├── middleware/
    │   ├── __init__.py
    │   └── hooks.py         # before_request / after_request conversions
    └── utils/
        ├── __init__.py
        └── helpers.py       # Standalone helper functions
"""

import re
import sys
import argparse
import textwrap
from pathlib import Path
from dataclasses import dataclass, field
from collections import defaultdict


# ═══════════════════════════════════════════════════════════════════════════
# DATA STRUCTURES
# ═══════════════════════════════════════════════════════════════════════════

@dataclass
class ParsedRoute:
    """A single route extracted from the Flask source."""
    methods: list[str]
    path: str
    original_path: str
    func_name: str
    func_source: str        # full function source including decorator
    decorator_source: str   # just the decorator line(s)
    start_line: int
    end_line: int
    prefix: str = ""        # e.g. "users", "auth" — first path segment


@dataclass
class ParsedHook:
    """A before_request / after_request / teardown hook."""
    hook_type: str
    func_name: str
    func_source: str
    start_line: int
    end_line: int


@dataclass
class ParsedErrorHandler:
    """An @app.errorhandler(code) function."""
    status_code: str
    func_name: str
    func_source: str
    start_line: int
    end_line: int


@dataclass
class ParsedFunction:
    """A standalone function not attached to a route."""
    func_name: str
    func_source: str
    start_line: int
    end_line: int


@dataclass
class ParsedClass:
    """A class definition (potential Pydantic model, DB model, etc.)."""
    class_name: str
    class_source: str
    start_line: int
    end_line: int


@dataclass
class ParsedApp:
    """Full parsed representation of a Flask application."""
    app_var: str = "app"
    imports: list[str] = field(default_factory=list)
    top_level_code: list[str] = field(default_factory=list)
    routes: list[ParsedRoute] = field(default_factory=list)
    hooks: list[ParsedHook] = field(default_factory=list)
    error_handlers: list[ParsedErrorHandler] = field(default_factory=list)
    functions: list[ParsedFunction] = field(default_factory=list)
    classes: list[ParsedClass] = field(default_factory=list)
    run_block: str = ""


# ═══════════════════════════════════════════════════════════════════════════
# HELPERS
# ═══════════════════════════════════════════════════════════════════════════

def convert_path_params(path: str) -> str:
    """Convert Flask <type:name> to FastAPI {name}."""
    path = re.sub(r"<(?:int|float|string|path|uuid):(\w+)>", r"{\1}", path)
    path = re.sub(r"<(\w+)>", r"{\1}", path)
    return path


def get_route_prefix(path: str) -> str:
    """Extract the first meaningful path segment as the router group name.
    /users/<id>         -> users
    /api/v1/orders      -> orders  (skips 'api' and version segments)
    /                   -> root
    """
    segments = [s for s in path.strip("/").split("/") if s and not s.startswith("<")]
    skip = {"api", "v1", "v2", "v3"}
    for seg in segments:
        if seg.lower() not in skip:
            return seg.lower()
    return "root"


def sanitize_module_name(name: str) -> str:
    """Turn a path segment into a valid Python module name."""
    name = re.sub(r"[^a-zA-Z0-9_]", "_", name)
    name = re.sub(r"_+", "_", name).strip("_")
    if not name or name[0].isdigit():
        name = "r_" + name
    return name


def _split_top_level(s: str) -> list[str]:
    """Split on commas respecting nesting."""
    parts, depth, current = [], 0, []
    for ch in s:
        if ch in ("(", "[", "{"):
            depth += 1; current.append(ch)
        elif ch in (")", "]", "}"):
            depth -= 1; current.append(ch)
        elif ch == "," and depth == 0:
            parts.append("".join(current)); current = []
        else:
            current.append(ch)
    if current:
        parts.append("".join(current))
    return parts


# ═══════════════════════════════════════════════════════════════════════════
# SOURCE PARSER — extracts structured pieces from a Flask app
# ═══════════════════════════════════════════════════════════════════════════

class FlaskSourceParser:
    """Parse a Flask source file into structured components."""

    def __init__(self, source: str):
        self.source = source
        self.lines = source.splitlines()

    def parse(self) -> ParsedApp:
        app = ParsedApp()
        self._find_app_var(app)
        self._extract_imports(app)
        self._extract_routes(app)
        self._extract_hooks(app)
        self._extract_error_handlers(app)
        self._extract_classes(app)
        self._extract_standalone_functions(app)
        self._extract_top_level_code(app)
        self._extract_run_block(app)
        return app

    def _find_app_var(self, app: ParsedApp):
        m = re.search(r"(\w+)\s*=\s*Flask\s*\(", self.source)
        if m:
            app.app_var = m.group(1)

    def _extract_imports(self, app: ParsedApp):
        for line in self.lines:
            stripped = line.strip()
            if stripped.startswith(("import ", "from ")):
                app.imports.append(line)

    def _extract_routes(self, app: ParsedApp):
        route_pattern = re.compile(
            r"^@(\w+)\.route\(\s*['\"]([^'\"]+)['\"]([^)]*)\)\s*$"
        )
        i = 0
        while i < len(self.lines):
            m = route_pattern.match(self.lines[i].strip())
            if m:
                path, rest = m.group(2), m.group(3)
                dec_start = i
                dec_lines = [self.lines[i]]
                i += 1
                while i < len(self.lines) and self.lines[i].strip().startswith("@"):
                    dec_lines.append(self.lines[i])
                    i += 1

                if i < len(self.lines) and self.lines[i].strip().startswith("def "):
                    func_name_m = re.match(r"\s*def\s+(\w+)\s*\(", self.lines[i])
                    func_name = func_name_m.group(1) if func_name_m else "unknown"
                    func_end = self._find_block_end(i)
                    func_lines = self.lines[i:func_end + 1]

                    methods_match = re.search(r"methods\s*=\s*\[([^\]]+)\]", rest)
                    if methods_match:
                        methods = [x.strip().strip("'\"").upper()
                                   for x in methods_match.group(1).split(",")]
                    else:
                        methods = ["GET"]

                    fastapi_path = convert_path_params(path)

                    app.routes.append(ParsedRoute(
                        methods=methods,
                        path=fastapi_path,
                        original_path=path,
                        func_name=func_name,
                        func_source="\n".join(func_lines),
                        decorator_source="\n".join(dec_lines),
                        start_line=dec_start,
                        end_line=func_end,
                        prefix=get_route_prefix(path),
                    ))
                    i = func_end + 1
                else:
                    i += 1
            else:
                i += 1

    def _extract_hooks(self, app: ParsedApp):
        hook_pattern = re.compile(
            r"^@(\w+)\.(before_request|after_request|teardown_appcontext|before_first_request)\s*$"
        )
        i = 0
        while i < len(self.lines):
            m = hook_pattern.match(self.lines[i].strip())
            if m:
                hook_type = m.group(2)
                i += 1
                while i < len(self.lines) and self.lines[i].strip().startswith("@"):
                    i += 1
                if i < len(self.lines) and self.lines[i].strip().startswith("def "):
                    func_name_m = re.match(r"\s*def\s+(\w+)\s*\(", self.lines[i])
                    func_name = func_name_m.group(1) if func_name_m else "hook"
                    func_end = self._find_block_end(i)
                    app.hooks.append(ParsedHook(
                        hook_type=hook_type,
                        func_name=func_name,
                        func_source="\n".join(self.lines[i:func_end + 1]),
                        start_line=i - 1,
                        end_line=func_end,
                    ))
                    i = func_end + 1
                else:
                    i += 1
            else:
                i += 1

    def _extract_error_handlers(self, app: ParsedApp):
        err_pattern = re.compile(r"^@(\w+)\.errorhandler\(\s*(\d+)\s*\)\s*$")
        i = 0
        while i < len(self.lines):
            m = err_pattern.match(self.lines[i].strip())
            if m:
                code = m.group(2)
                dec_start = i
                i += 1
                while i < len(self.lines) and self.lines[i].strip().startswith("@"):
                    i += 1
                if i < len(self.lines) and self.lines[i].strip().startswith("def "):
                    func_name_m = re.match(r"\s*def\s+(\w+)\s*\(", self.lines[i])
                    func_name = func_name_m.group(1) if func_name_m else "error_handler"
                    func_end = self._find_block_end(i)
                    app.error_handlers.append(ParsedErrorHandler(
                        status_code=code,
                        func_name=func_name,
                        func_source="\n".join(self.lines[i:func_end + 1]),
                        start_line=dec_start,
                        end_line=func_end,
                    ))
                    i = func_end + 1
                else:
                    i += 1
            else:
                i += 1

    def _extract_classes(self, app: ParsedApp):
        i = 0
        while i < len(self.lines):
            if self.lines[i].strip().startswith("class "):
                class_name_m = re.match(r"\s*class\s+(\w+)", self.lines[i])
                class_name = class_name_m.group(1) if class_name_m else "Unknown"
                end = self._find_block_end(i)
                app.classes.append(ParsedClass(
                    class_name=class_name,
                    class_source="\n".join(self.lines[i:end + 1]),
                    start_line=i,
                    end_line=end,
                ))
                i = end + 1
            else:
                i += 1

    def _extract_standalone_functions(self, app: ParsedApp):
        claimed = set()
        for lst in [app.routes, app.hooks, app.error_handlers, app.classes]:
            for item in lst:
                claimed.update(range(item.start_line, item.end_line + 1))

        i = 0
        while i < len(self.lines):
            stripped = self.lines[i].strip()
            if i not in claimed and stripped.startswith("def "):
                func_name_m = re.match(r"def\s+(\w+)\s*\(", stripped)
                func_name = func_name_m.group(1) if func_name_m else "func"
                end = self._find_block_end(i)
                app.functions.append(ParsedFunction(
                    func_name=func_name,
                    func_source="\n".join(self.lines[i:end + 1]),
                    start_line=i,
                    end_line=end,
                ))
                i = end + 1
            else:
                i += 1

    def _extract_top_level_code(self, app: ParsedApp):
        claimed = set()
        for lst in [app.routes, app.hooks, app.error_handlers, app.classes, app.functions]:
            for item in lst:
                claimed.update(range(item.start_line, item.end_line + 1))

        for i, line in enumerate(self.lines):
            if i in claimed:
                continue
            stripped = line.strip()
            if (not stripped or stripped.startswith(("#", "import ", "from ", "@"))
                    or "Flask(" in line or "if __name__" in line or "app.run(" in line):
                continue
            if re.match(r"^[A-Z_][\w.]*\s*[=\[]", stripped) or "app.config" in stripped:
                app.top_level_code.append(line)

    def _extract_run_block(self, app: ParsedApp):
        for i, line in enumerate(self.lines):
            if re.match(r"if\s+__name__\s*==", line.strip()):
                end = self._find_block_end(i)
                app.run_block = "\n".join(self.lines[i:end + 1])
                break

    def _find_block_end(self, start: int) -> int:
        if start >= len(self.lines):
            return start
        first_line = self.lines[start]
        base_indent = len(first_line) - len(first_line.lstrip())
        i = start + 1
        last_content = start
        while i < len(self.lines):
            line = self.lines[i]
            stripped = line.strip()
            if not stripped or stripped.startswith("#"):
                i += 1
                continue
            current_indent = len(line) - len(line.lstrip())
            if current_indent <= base_indent:
                break
            last_content = i
            i += 1
        return last_content


# ═══════════════════════════════════════════════════════════════════════════
# CODE TRANSFORMER — applies Flask->FastAPI conversions to source strings
# ═══════════════════════════════════════════════════════════════════════════

class CodeTransformer:
    """Stateless transforms applied to source code strings."""

    @staticmethod
    def convert_route_decorator(original_path: str, methods: list[str],
                                router_var: str = "router") -> str:
        fastapi_path = convert_path_params(original_path)
        decorators = []
        for method in methods:
            http = method.lower()
            if http not in ("get", "post", "put", "patch", "delete", "options", "head"):
                http = "api_route"
            decorators.append(f'@{router_var}.{http}("{fastapi_path}")')
        return "\n".join(decorators)

    @staticmethod
    def convert_function_body(src: str) -> str:
        """Apply all inline Flask->FastAPI conversions to source code."""
        # request.args
        src = re.sub(r"request\.args\.get\(", "request.query_params.get(", src)
        src = re.sub(r"request\.args\[", "request.query_params[", src)
        src = re.sub(r"request\.args", "request.query_params", src)

        # request.form
        src = re.sub(
            r"request\.form\.get\(([^)]+)\)",
            r"(await request.form()).get(\1)  # TODO: consider Form() params",
            src,
        )
        src = re.sub(
            r"request\.form\[([^\]]+)\]",
            r"(await request.form())[\1]  # TODO: consider Form() params",
            src,
        )

        # request.json / get_json
        src = re.sub(
            r"request\.get_json\(\s*\)",
            "await request.json()  # TODO: consider a Pydantic model param",
            src,
        )
        src = re.sub(
            r"request\.json(?!\s*\()",
            "await request.json()  # TODO: consider a Pydantic model param",
            src,
        )

        # request.files
        src = re.sub(
            r"request\.files\[([^\]]+)\]",
            r"# TODO: replace with UploadFile parameter — request.files[\1]",
            src,
        )
        src = re.sub(
            r"request\.files\.get\(([^)]+)\)",
            r"# TODO: replace with Optional[UploadFile] parameter",
            src,
        )

        # jsonify
        src = re.sub(r"jsonify\((\{[^}]*\})\)", r"\1", src)

        def jsonify_kwargs(m):
            inner = m.group(1).strip()
            if not inner:
                return "{}"
            pairs = []
            for part in _split_top_level(inner):
                part = part.strip()
                if "=" in part:
                    k, v = part.split("=", 1)
                    pairs.append(f'"{k.strip()}": {v.strip()}')
                else:
                    return part
            return "{" + ", ".join(pairs) + "}"

        src = re.sub(r"jsonify\(([^)]*)\)", jsonify_kwargs, src)

        # abort
        def abort_repl(m):
            code, msg = m.group(1), m.group(2)
            if msg:
                return f"raise HTTPException(status_code={code}, detail={msg.strip().lstrip(',').strip()})"
            return f"raise HTTPException(status_code={code})"

        src = re.sub(r"abort\(\s*(\d+)\s*(,[^)]*)?\)", abort_repl, src)

        # render_template
        def tmpl_repl(m):
            template, args = m.group(1), (m.group(2) or "").strip()
            ctx = '"request": request'
            if args:
                ctx += f", {args.lstrip(',').strip()}"
            return f'templates.TemplateResponse("{template}", {{{ctx}}})'

        src = re.sub(r"render_template\(\s*['\"]([^'\"]+)['\"]\s*(,[^)]*)?\)", tmpl_repl, src)

        # make_response
        src = re.sub(r"make_response\(([^)]+)\)", r"Response(\1)", src)

        # url_for
        src = re.sub(
            r"url_for\(([^)]+)\)",
            r"url_for(\1)  # TODO: replace with app.url_path_for()",
            src,
        )

        return src


# ═══════════════════════════════════════════════════════════════════════════
# SINGLE-FILE EMITTER — produces one converted file (original behavior)
# ═══════════════════════════════════════════════════════════════════════════

class SingleFileEmitter:
    """Emit a single converted FastAPI file from a ParsedApp."""

    def __init__(self, parsed: ParsedApp, source: str):
        self.parsed = parsed
        self.source = source

    def emit(self) -> str:
        src = self.source
        needs = self._detect_needs(src)

        # Replace imports
        src = re.sub(r"^from flask import.*$", "# [FASTAPI_IMPORTS]", src, flags=re.MULTILINE)
        src = re.sub(r"^import flask.*$", "# [FASTAPI_IMPORTS]", src, flags=re.MULTILINE)

        # App init
        src = re.sub(r"(\w+)\s*=\s*Flask\s*\([^)]*\)", r"\1 = FastAPI()", src)

        # Blueprint -> APIRouter
        def bp_repl(m):
            var, args = m.group(1), m.group(2)
            prefix_m = re.search(r"url_prefix\s*=\s*['\"]([^'\"]+)['\"]", args)
            prefix = prefix_m.group(1) if prefix_m else ""
            name_m = re.search(r"['\"](\w+)['\"]", args)
            name = name_m.group(1) if name_m else var
            return f'{var} = APIRouter(prefix="{prefix}", tags=["{name}"])'

        src = re.sub(r"(\w+)\s*=\s*Blueprint\s*\(([^)]*)\)", bp_repl, src)
        src = re.sub(r"\.register_blueprint\(", ".include_router(", src)

        # Route decorators
        def route_repl(m):
            obj, path, rest = m.group(1), m.group(2), m.group(3) or ""
            path = convert_path_params(path)
            methods_m = re.search(r"methods\s*=\s*\[([^\]]+)\]", rest)
            methods = ([x.strip().strip("'\"").upper() for x in methods_m.group(1).split(",")]
                       if methods_m else ["GET"])
            valid = ("get", "post", "put", "patch", "delete", "options", "head")
            return "\n".join(
                f'@{obj}.{meth.lower() if meth.lower() in valid else "api_route"}("{path}")'
                for meth in methods
            )

        src = re.sub(r"@(\w+)\.route\(\s*['\"]([^'\"]+)['\"]([^)]*)\)", route_repl, src)

        # Body transforms
        src = CodeTransformer.convert_function_body(src)

        # Error handlers
        src = re.sub(r"@(\w+)\.errorhandler\(\s*(\d+)\s*\)", r"@\1.exception_handler(\2)", src)

        # Hooks
        src = re.sub(r"@(\w+)\.before_request", r"@\1.middleware('http')  # from before_request", src)
        src = re.sub(r"@(\w+)\.after_request", r"@\1.middleware('http')  # from after_request", src)

        # Build imports
        new_imports = self._build_imports(needs)
        src = src.replace("# [FASTAPI_IMPORTS]", new_imports, 1)
        src = re.sub(r"# \[FASTAPI_IMPORTS\]\n?", "", src)

        # app.run -> uvicorn
        run_pat = r'if\s+__name__\s*==\s*["\']__main__["\']\s*:\s*\n\s*app\.run\(([^)]*)\)'

        def run_repl(m):
            args = m.group(1)
            host_m = re.search(r"host\s*=\s*['\"]([^'\"]+)['\"]", args)
            port_m = re.search(r"port\s*=\s*(\d+)", args)
            host = host_m.group(1) if host_m else "0.0.0.0"
            port = port_m.group(1) if port_m else "8000"
            return (f'if __name__ == "__main__":\n'
                    f'    import uvicorn\n'
                    f'    uvicorn.run(app, host="{host}", port={port})')

        src = re.sub(run_pat, run_repl, src)
        return src

    def _detect_needs(self, src: str) -> dict[str, bool]:
        return {
            "query": "request.args" in src or "request.values" in src,
            "form": "request.form" in src,
            "body": "request.json" in src or "request.get_json" in src,
            "httpexception": "abort(" in src,
            "request": "request." in src,
            "response": "make_response" in src or "Response(" in src,
            "apirouter": bool(re.search(r"Blueprint\s*\(", src)),
            "basemodel": "request.json" in src or "request.get_json" in src,
            "middleware": "before_request" in src or "after_request" in src,
            "jinja": "render_template" in src,
        }

    def _build_imports(self, needs: dict) -> str:
        lines = []
        fi = ["FastAPI"]
        for key, name in [("query", "Query"), ("form", "Form"), ("body", "Body"),
                          ("httpexception", "HTTPException"), ("request", "Request"),
                          ("response", "Response"), ("apirouter", "APIRouter")]:
            if needs.get(key):
                fi.append(name)
        lines.append(f"from fastapi import {', '.join(sorted(fi))}")
        if needs.get("response"):
            lines.append("from fastapi.responses import JSONResponse, HTMLResponse")
        if needs.get("basemodel"):
            lines.append("from pydantic import BaseModel")
        if needs.get("middleware"):
            lines.append("from starlette.middleware.base import BaseHTTPMiddleware")
        if needs.get("jinja"):
            lines.append("from fastapi.templating import Jinja2Templates")
            lines.append('templates = Jinja2Templates(directory="templates")')
        lines.append("")
        return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════
# MODULARIZED EMITTER — produces a full project directory
# ═══════════════════════════════════════════════════════════════════════════

class ModularEmitter:
    """Emit a structured multi-file FastAPI project from a ParsedApp."""

    def __init__(self, parsed: ParsedApp):
        self.parsed = parsed
        self.warnings: list[str] = []

    def emit(self) -> dict[str, str]:
        """Return {relative_path: file_content} for the whole project."""
        files: dict[str, str] = {}

        # Group routes by prefix
        route_groups: dict[str, list[ParsedRoute]] = defaultdict(list)
        for r in self.parsed.routes:
            group = sanitize_module_name(r.prefix)
            route_groups[group].append(r)

        # --- routers/ ---
        files["routers/__init__.py"] = self._emit_routers_init(route_groups)
        for group_name, routes in route_groups.items():
            files[f"routers/{group_name}.py"] = self._emit_router_file(group_name, routes)

        # --- models/ ---
        files["models/__init__.py"] = ""
        files["models/schemas.py"] = self._emit_schemas()

        # --- middleware/ ---
        if self.parsed.hooks:
            files["middleware/__init__.py"] = ""
            files["middleware/hooks.py"] = self._emit_middleware()
        else:
            files["middleware/__init__.py"] = "# No middleware detected\n"

        # --- utils/ ---
        if self.parsed.functions:
            files["utils/__init__.py"] = ""
            files["utils/helpers.py"] = self._emit_helpers()
        else:
            files["utils/__init__.py"] = "# No standalone helpers detected\n"

        # --- config.py ---
        files["config.py"] = self._emit_config()

        # --- dependencies.py ---
        files["dependencies.py"] = self._emit_dependencies()

        # --- main.py ---
        files["main.py"] = self._emit_main(route_groups)

        return files

    # -------------------------------------------------------------------
    # Router files
    # -------------------------------------------------------------------
    def _emit_routers_init(self, groups: dict) -> str:
        imports = []
        for name in sorted(groups):
            imports.append(f"from .{name} import router as {name}_router")
        return "\n".join(imports) + "\n"

    def _emit_router_file(self, group_name: str, routes: list[ParsedRoute]) -> str:
        lines = []
        combined_src = "\n".join(r.func_source for r in routes)
        needs_httpexc = "abort(" in combined_src
        needs_request = "request." in combined_src
        needs_response = "make_response" in combined_src or "Response(" in combined_src
        needs_jinja = "render_template" in combined_src

        # Imports
        fi = ["APIRouter"]
        if needs_httpexc:
            fi.append("HTTPException")
        if needs_request:
            fi.append("Request")
        if needs_response:
            fi.append("Response")
        lines.append(f"from fastapi import {', '.join(sorted(fi))}")
        if needs_response:
            lines.append("from fastapi.responses import JSONResponse, HTMLResponse")
        if needs_jinja:
            lines.append("from fastapi.templating import Jinja2Templates")
        lines.append("")

        # Common prefix
        common_prefix = self._find_common_prefix(routes)
        lines.append(f'router = APIRouter(prefix="{common_prefix}", tags=["{group_name}"])')
        if needs_jinja:
            lines.append('templates = Jinja2Templates(directory="templates")')
        lines.append("")
        lines.append("")

        # Emit each route
        for route in routes:
            relative_path = route.path
            if common_prefix and relative_path.startswith(common_prefix):
                relative_path = relative_path[len(common_prefix):]
            if not relative_path:
                relative_path = "/"
            if not relative_path.startswith("/"):
                relative_path = "/" + relative_path

            # Decorator
            for method in route.methods:
                http = method.lower()
                if http not in ("get", "post", "put", "patch", "delete", "options", "head"):
                    http = "api_route"
                lines.append(f'@router.{http}("{relative_path}")')

            # Converted function body
            converted_body = CodeTransformer.convert_function_body(route.func_source)
            lines.append(converted_body)
            lines.append("")
            lines.append("")

        return "\n".join(lines)

    def _find_common_prefix(self, routes: list[ParsedRoute]) -> str:
        if not routes:
            return ""
        paths = [r.path for r in routes]
        if len(paths) == 1:
            parts = paths[0].rstrip("/").rsplit("/", 1)
            return parts[0] if len(parts) > 1 else ""

        split_paths = [p.strip("/").split("/") for p in paths]
        common = []
        for segments in zip(*split_paths):
            if len(set(segments)) == 1 and not segments[0].startswith("{"):
                common.append(segments[0])
            else:
                break
        return "/" + "/".join(common) if common else ""

    # -------------------------------------------------------------------
    # Schemas (Pydantic models)
    # -------------------------------------------------------------------
    def _emit_schemas(self) -> str:
        lines = [
            '"""',
            "Pydantic models / schemas for request and response validation.",
            "",
            "TODO: Define models for each endpoint that uses request.json / request.form.",
            "      Replace raw dict access in router handlers with typed model parameters.",
            '"""',
            "",
            "from pydantic import BaseModel",
            "from typing import Optional",
            "",
            "",
        ]

        # Include user-defined classes
        for cls in self.parsed.classes:
            lines.append(cls.class_source)
            lines.append("")
            lines.append("")

        # Placeholder models for routes using request.json
        json_routes = [r for r in self.parsed.routes
                       if "request.json" in r.func_source or "request.get_json" in r.func_source]
        if json_routes:
            lines.append("# --- Auto-generated placeholders for routes using request.json ---")
            lines.append("")
            for r in json_routes:
                model_name = "".join(w.capitalize() for w in r.func_name.split("_")) + "Request"
                lines.append(f"class {model_name}(BaseModel):")
                lines.append(f'    """Placeholder for {r.methods} {r.original_path}"""')
                lines.append("    # TODO: add fields based on expected JSON body")
                lines.append("    pass")
                lines.append("")
                lines.append("")

        if not self.parsed.classes and not json_routes:
            lines.append("# No models detected — add your Pydantic schemas here.")
            lines.append("")

        return "\n".join(lines)

    # -------------------------------------------------------------------
    # Middleware
    # -------------------------------------------------------------------
    def _emit_middleware(self) -> str:
        lines = [
            '"""',
            "Middleware converted from Flask before_request / after_request hooks.",
            "",
            "These are registered in main.py via app.middleware('http').",
            '"""',
            "",
            "from fastapi import Request, Response",
            "from starlette.middleware.base import BaseHTTPMiddleware",
            "",
            "",
        ]

        for hook in self.parsed.hooks:
            lines.append(f"# Originally: @app.{hook.hook_type}")
            if hook.hook_type in ("before_request", "before_first_request"):
                lines.append(f"async def {hook.func_name}_middleware(request: Request, call_next):")
                lines.append(f"    # --- {hook.hook_type} logic ---")
                body_lines = hook.func_source.splitlines()
                for bl in body_lines[1:]:
                    converted = CodeTransformer.convert_function_body(bl)
                    lines.append(f"    {converted.strip()}")
                lines.append("    response = await call_next(request)")
                lines.append("    return response")
            elif hook.hook_type == "after_request":
                lines.append(f"async def {hook.func_name}_middleware(request: Request, call_next):")
                lines.append("    response = await call_next(request)")
                lines.append(f"    # --- {hook.hook_type} logic ---")
                body_lines = hook.func_source.splitlines()
                for bl in body_lines[1:]:
                    converted = CodeTransformer.convert_function_body(bl)
                    lines.append(f"    {converted.strip()}")
                lines.append("    return response")
            else:
                lines.append(f"# TODO: convert {hook.hook_type} manually")
                lines.append(CodeTransformer.convert_function_body(hook.func_source))

            lines.append("")
            lines.append("")

        return "\n".join(lines)

    # -------------------------------------------------------------------
    # Helpers / utils
    # -------------------------------------------------------------------
    def _emit_helpers(self) -> str:
        lines = ['"""Standalone helper functions extracted from the Flask app."""', ""]
        for func in self.parsed.functions:
            lines.append(CodeTransformer.convert_function_body(func.func_source))
            lines.append("")
            lines.append("")
        return "\n".join(lines)

    # -------------------------------------------------------------------
    # Config
    # -------------------------------------------------------------------
    def _emit_config(self) -> str:
        lines = [
            '"""',
            "Application configuration.",
            "",
            "Converted from Flask app.config and top-level constants.",
            '"""',
            "",
            "from pydantic_settings import BaseSettings",
            "",
            "",
            "class Settings(BaseSettings):",
            '    """',
            "    Environment-driven configuration.",
            "    Set values via environment variables or a .env file.",
            '    """',
            "",
        ]

        config_keys = []
        for code_line in self.parsed.top_level_code:
            m = re.match(
                r"\s*(?:app\.config\[?['\"](\w+)['\"]\]?\s*=\s*(.+)|([A-Z_]+)\s*=\s*(.+))",
                code_line.strip(),
            )
            if m:
                key = m.group(1) or m.group(3)
                val = m.group(2) or m.group(4)
                config_keys.append((key, val.strip()))

        if config_keys:
            for key, val in config_keys:
                lines.append(f"    {key.lower()}: str = {val}")
        else:
            lines.append('    app_name: str = "FastAPI App"')
            lines.append("    debug: bool = False")
            lines.append('    secret_key: str = "change-me"')

        lines.extend(["", "", "settings = Settings()", ""])
        return "\n".join(lines)

    # -------------------------------------------------------------------
    # Dependencies
    # -------------------------------------------------------------------
    def _emit_dependencies(self) -> str:
        return textwrap.dedent('''\
            """
            Shared dependencies (database sessions, auth, rate limiting, etc.).

            Use FastAPI\'s Depends() to inject these into route handlers.
            Example:
                from dependencies import get_db

                @router.get("/items")
                async def list_items(db=Depends(get_db)):
                    ...
            """

            # from config import settings


            # async def get_db():
            #     """Yield a database session."""
            #     db = SessionLocal()
            #     try:
            #         yield db
            #     finally:
            #         db.close()


            # async def get_current_user():
            #     """Dependency for authenticated routes."""
            #     pass
        ''')

    # -------------------------------------------------------------------
    # main.py
    # -------------------------------------------------------------------
    def _emit_main(self, route_groups: dict) -> str:
        lines = [
            '"""',
            "FastAPI application entry point.",
            "",
            "Run with:  uvicorn main:app --reload",
            '"""',
            "",
            "from fastapi import FastAPI, Request",
        ]

        if self.parsed.error_handlers:
            lines.append("from fastapi import HTTPException")
            lines.append("from fastapi.responses import JSONResponse")

        lines.append("")

        # Import routers
        for group_name in sorted(route_groups):
            lines.append(f"from routers.{group_name} import router as {group_name}_router")

        if self.parsed.hooks:
            hook_names = [h.func_name + "_middleware" for h in self.parsed.hooks]
            lines.append(f"from middleware.hooks import {', '.join(hook_names)}")

        lines.append("from config import settings")
        lines.append("")
        lines.append("")
        lines.append("app = FastAPI(title=settings.app_name)")
        lines.append("")

        # Middleware
        if self.parsed.hooks:
            lines.append("# --- Middleware (converted from Flask hooks) ---")
            for hook in self.parsed.hooks:
                lines.append(f"app.middleware('http')({hook.func_name}_middleware)")
            lines.append("")

        # Routers
        lines.append("# --- Routers ---")
        for group_name in sorted(route_groups):
            lines.append(f"app.include_router({group_name}_router)")
        lines.append("")

        # Error handlers
        if self.parsed.error_handlers:
            lines.append("")
            lines.append("# --- Error handlers ---")
            for eh in self.parsed.error_handlers:
                converted = CodeTransformer.convert_function_body(eh.func_source)
                lines.append(f"@app.exception_handler({eh.status_code})")
                lines.append(converted)
                lines.append("")

        # Lifecycle events
        lines.append("")
        lines.append("# --- Lifecycle events ---")
        lines.append("# @app.on_event('startup')")
        lines.append("# async def startup():")
        lines.append("#     pass")
        lines.append("")

        # Run block
        lines.append("")
        lines.append('if __name__ == "__main__":')
        lines.append("    import uvicorn")

        host, port = "0.0.0.0", "8000"
        if self.parsed.run_block:
            host_m = re.search(r"host\s*=\s*['\"]([^'\"]+)['\"]", self.parsed.run_block)
            port_m = re.search(r"port\s*=\s*(\d+)", self.parsed.run_block)
            if host_m:
                host = host_m.group(1)
            if port_m:
                port = port_m.group(1)

        lines.append(f'    uvicorn.run(app, host="{host}", port={port})')
        lines.append("")
        return "\n".join(lines)


# ═══════════════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════════════

def main():
    ap = argparse.ArgumentParser(
        description="Convert a Flask app to FastAPI (single file or modularized project).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=textwrap.dedent("""\
            Examples:
              # Single file (default)
              python flask_to_fastapi.py my_app.py
              python flask_to_fastapi.py my_app.py -o converted.py

              # Modularized project
              python flask_to_fastapi.py my_app.py --modularize
              python flask_to_fastapi.py my_app.py --modularize -o my_project/

              # Preview without writing
              python flask_to_fastapi.py my_app.py --modularize --dry-run
        """),
    )
    ap.add_argument("input", help="Path to the Flask application file")
    ap.add_argument("-o", "--output", help="Output path (file or directory)")
    ap.add_argument("--modularize", action="store_true",
                    help="Split into a multi-file project structure")
    ap.add_argument("--dry-run", action="store_true",
                    help="Print output to stdout instead of writing files")
    args = ap.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"Error: {input_path} not found.", file=sys.stderr)
        sys.exit(1)

    source = input_path.read_text(encoding="utf-8")

    if args.modularize:
        parser_obj = FlaskSourceParser(source)
        parsed = parser_obj.parse()
        emitter = ModularEmitter(parsed)
        files = emitter.emit()

        if args.dry_run:
            for fpath, content in sorted(files.items()):
                print(f"\n{'═' * 60}")
                print(f"  {fpath}")
                print(f"{'═' * 60}")
                print(content)
        else:
            out_dir = Path(args.output) if args.output else Path(input_path.stem + "_fastapi")
            out_dir.mkdir(parents=True, exist_ok=True)
            for rel_path, content in files.items():
                full_path = out_dir / rel_path
                full_path.parent.mkdir(parents=True, exist_ok=True)
                full_path.write_text(content, encoding="utf-8")

            route_count = len(parsed.routes)
            file_count = len(files)
            groups = set(r.prefix for r in parsed.routes)

            print(f"✅ Modularized: {input_path} -> {out_dir}/")
            print(f"   {route_count} routes across {len(groups)} router(s), {file_count} files generated")
            print()
            print("   Project structure:")
            for rel_path in sorted(files):
                print(f"   {out_dir}/{rel_path}")
            print()
            if emitter.warnings:
                print("⚠️  Warnings:")
                for w in emitter.warnings:
                    print(f"   • {w}")
                print()
            print("Next steps:")
            print("   pip install fastapi uvicorn pydantic-settings")
            print(f"   cd {out_dir}")
            print("   uvicorn main:app --reload")
    else:
        parser_obj = FlaskSourceParser(source)
        parsed = parser_obj.parse()
        emitter = SingleFileEmitter(parsed, source)
        result = emitter.emit()

        if args.dry_run:
            print(result)
        else:
            output_path = (Path(args.output) if args.output
                           else input_path.with_stem(input_path.stem + "_fastapi"))
            output_path.write_text(result, encoding="utf-8")
            print(f"✅ Converted: {input_path} -> {output_path}")
            print("   Review TODO comments for manual adjustments.")
            print()
            print("Next steps:")
            print("   pip install fastapi uvicorn")
            print(f"   uvicorn {output_path.stem}:app --reload")


if __name__ == "__main__":
    main()
