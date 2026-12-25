#!/usr/bin/env python3
# DUTS APK Panel - backend stdlib para rodar em iSH/Alpine
# Uso: python3 server.py [porta]
# Estrutura esperada ao lado deste arquivo:
#   panel.html
#   apks/   (coloque os .apk aqui)
#   out/    (criado automaticamente)

import json
import os
import shutil
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APK_DIR = ROOT / "apks"
OUT_DIR = ROOT / "out"
PANEL = ROOT / "panel.html"

APK_DIR.mkdir(exist_ok=True)
OUT_DIR.mkdir(exist_ok=True)


def find_decompiler():
    """Retorna (nome, argv_builder) do primeiro descompilador disponivel.
    jadx e preferido porque gera Java legivel; apktool e o fallback (smali)."""
    if shutil.which("jadx"):
        def build(apk, out):
            return ["jadx", "-d", str(out), "--no-res", str(apk)]
        return "jadx", build
    if shutil.which("apktool"):
        def build(apk, out):
            return ["apktool", "d", "-f", "-o", str(out), str(apk)]
        return "apktool", build
    return None, None


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{unit}" if unit == "B" else f"{n:.1f}{unit}"
        n /= 1024
    return f"{n:.1f}TB"


def list_apks():
    items = []
    for p in sorted(APK_DIR.glob("*.apk")):
        items.append({"name": p.name, "size": human_size(p.stat().st_size)})
    return items


def decompile_one(apk_name):
    """Valida o nome (impede path traversal), roda o descompilador.
    Retorna dict no formato que o panel.html espera."""
    # Fronteira real: nome vem do cliente. So aceita basename .apk dentro de APK_DIR.
    if not apk_name or "/" in apk_name or "\\" in apk_name or not apk_name.endswith(".apk"):
        return {"ok": False, "error": "nome de apk invalido"}
    apk_path = (APK_DIR / apk_name).resolve()
    if apk_path.parent != APK_DIR.resolve() or not apk_path.is_file():
        return {"ok": False, "error": f"apk nao encontrado: {apk_name}"}

    tool, build = find_decompiler()
    if tool is None:
        return {"ok": False, "error": "nenhum descompilador no PATH (instale jadx ou apktool)"}

    out_path = OUT_DIR / apk_path.stem
    if out_path.exists():
        shutil.rmtree(out_path, ignore_errors=True)
    out_path.mkdir(parents=True, exist_ok=True)

    try:
        proc = subprocess.run(
            build(apk_path, out_path),
            capture_output=True, text=True, timeout=600,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"{tool} timeout em {apk_name}"}
    except OSError as e:
        return {"ok": False, "error": f"falha ao executar {tool}: {e}"}

    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-400:]
        return {"ok": False, "error": f"{tool} rc={proc.returncode}: {tail}"}

    return {"ok": True, "out": str(out_path.relative_to(ROOT))}


def output_tree():
    """Arvore rasa da pasta out/ (2 niveis) para o painel nao engasgar em APK grande."""
    if not any(OUT_DIR.iterdir()):
        return ""
    lines = []
    for top in sorted(OUT_DIR.iterdir()):
        if top.is_dir():
            lines.append(f"{top.name}/")
            for sub in sorted(top.iterdir())[:40]:
                suffix = "/" if sub.is_dir() else ""
                lines.append(f"  {sub.name}{suffix}")
            if len(list(top.iterdir())) > 40:
                lines.append("  ...")
        else:
            lines.append(top.name)
    return "\n".join(lines)


class Handler(BaseHTTPRequestHandler):
    server_version = "DUTS/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (self.log_date_time_string(), fmt % args))

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return {}
        if n <= 0 or n > 1_000_000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    def do_GET(self):
        if self.path in ("/", "/panel.html", "/index.html"):
            if not PANEL.is_file():
                self._send(404, {"error": "panel.html ausente"}, "application/json")
                return
            self._send(200, PANEL.read_bytes(), "text/html; charset=utf-8")
            return
        if self.path == "/api/apks":
            self._send(200, {"dir": str(APK_DIR), "apks": list_apks()})
            return
        if self.path == "/api/output":
            self._send(200, {"tree": output_tree()})
            return
        self._send(404, {"error": "rota desconhecida"})

    def do_POST(self):
        if self.path == "/api/decompile":
            data = self._read_json()
            self._send(200, decompile_one(data.get("apk", "")))
            return
        if self.path == "/api/decompile_all":
            results = []
            for a in list_apks():
                r = decompile_one(a["name"])
                results.append({"apk": a["name"], **r})
            self._send(200, {"ok": True, "results": results})
            return
        if self.path == "/api/clean":
            try:
                for child in OUT_DIR.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink()
                self._send(200, {"ok": True})
            except OSError as e:
                self._send(200, {"ok": False, "error": str(e)})
            return
        self._send(404, {"error": "rota desconhecida"})


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"DUTS APK Panel em http://0.0.0.0:{port}/  (APKs: {APK_DIR})")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nencerrando")
        srv.shutdown()


if __name__ == "__main__":
    main()