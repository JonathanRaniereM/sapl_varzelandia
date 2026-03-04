import json
import os
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path

from django.conf import settings
from django.http import JsonResponse, FileResponse, Http404
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt

import mammoth

PREVIEW_DIR = Path(getattr(settings, "MEDIA_ROOT", "/tmp")) / "docx_previews"


def _ensure_preview_dir():
    PREVIEW_DIR.mkdir(parents=True, exist_ok=True)


def _safe_name(name: str) -> str:
    name = (name or "documento").strip().replace("\x00", "")
    return "".join(c for c in name if c.isalnum() or c in (" ", ".", "_", "-", "(", ")")).strip()[:120] or "documento"


def find_soffice():
    # 1) variável de ambiente
    p = os.getenv("SOFFICE_PATH")
    if p and Path(p).exists():
        return p

    # 2) PATH
    p = shutil.which("soffice") or shutil.which("soffice.exe") or shutil.which("libreoffice")
    if p:
        return p

    # 3) fallback Windows
    for wp in (
        r"C:\Program Files\LibreOffice\program\soffice.exe",
        r"C:\Program Files (x86)\LibreOffice\program\soffice.exe",
    ):
        if Path(wp).exists():
            return wp

    return None


def _convert_docx_to_pdf(docx_path: Path, out_dir: Path) -> Path:
    soffice = find_soffice()
    if not soffice:
        raise RuntimeError("LibreOffice (soffice) não encontrado. Configure SOFFICE_PATH ou instale e coloque no PATH.")

    cmd = [
        soffice,
        "--headless",
        "--nologo",
        "--nofirststartwizard",
        "--convert-to", "pdf",
        "--outdir", str(out_dir),
        str(docx_path),
    ]
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"Falha no LibreOffice: {p.stderr.strip() or p.stdout.strip() or 'erro desconhecido'}")

    pdf_path = out_dir / (docx_path.stem + ".pdf")
    if not pdf_path.exists():
        raise RuntimeError("Conversão PDF falhou (arquivo não gerado).")
    return pdf_path


def _convert_docx_to_html(docx_path: Path) -> str:
    with open(docx_path, "rb") as f:
        result = mammoth.convert_to_html(f)
    html = result.value or ""
    return f"""
    <div style="font-family:system-ui,-apple-system,Segoe UI,Roboto,Arial,sans-serif; font-size:14px; line-height:1.55; color:rgba(0,0,0,.88);">
      {html}
    </div>
    """


@method_decorator(csrf_exempt, name="dispatch")
class DocxConvertView(View):
    def post(self, request, *args, **kwargs):
        _ensure_preview_dir()

        up = request.FILES.get("docx")
        out = (request.POST.get("out") or "pdf").lower().strip()
        if out not in ("pdf", "html"):
            return JsonResponse({"ok": False, "error": "Saída inválida. Use pdf ou html."}, status=400)

        if not up or not up.name.lower().endswith(".docx"):
            return JsonResponse({"ok": False, "error": "Envie um arquivo .docx."}, status=400)

        preview_id = uuid.uuid4().hex
        base = _safe_name(Path(up.name).stem)

        pdf_ok = False
        html_ok = False
        html_preview = None

        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            docx_path = td / f"{base}.docx"
            with open(docx_path, "wb") as w:
                for chunk in up.chunks():
                    w.write(chunk)

            # tenta gerar HTML (leve)
            try:
                html = _convert_docx_to_html(docx_path)
                (PREVIEW_DIR / f"{preview_id}.html").write_text(html, encoding="utf-8")
                html_ok = True
                html_preview = html
            except Exception:
                html_ok = False

            # tenta gerar PDF (pesado)
            try:
                pdf_path = _convert_docx_to_pdf(docx_path, td)
                shutil.copy2(pdf_path, PREVIEW_DIR / f"{preview_id}.pdf")
                pdf_ok = True
            except Exception as e:
                # se o usuário pediu PDF e falhou, retorna erro
                if out == "pdf":
                    return JsonResponse({"ok": False, "error": str(e)}, status=500)

        if not (pdf_ok or html_ok):
            return JsonResponse({"ok": False, "error": "Não consegui gerar PDF nem HTML."}, status=500)

        # URLs (preview = inline, download = attachment)
        preview_url_pdf = f"/materia/docx/preview/{preview_id}/?format=pdf"
        preview_url_html = f"/materia/docx/preview/{preview_id}/?format=html"
        download_url_pdf = f"/materia/docx/preview/{preview_id}/?format=pdf&download=1&name={base}.pdf"
        download_url_html = f"/materia/docx/preview/{preview_id}/?format=html&download=1&name={base}.html"

        return JsonResponse({
            "ok": True,
            "preview_id": preview_id,

            "filename_pdf": f"{base}.pdf" if pdf_ok else None,
            "filename_html": f"{base}.html" if html_ok else None,

            "preview_url_pdf": preview_url_pdf if pdf_ok else None,
            "preview_url_html": preview_url_html if html_ok else None,

            "download_url_pdf": download_url_pdf if pdf_ok else None,
            "download_url_html": download_url_html if html_ok else None,

            "html_preview": html_preview if html_ok else None,
        })


class DocxPreviewView(View):
    def get(self, request, preview_id, *args, **kwargs):
        _ensure_preview_dir()

        fmt = (request.GET.get("format") or "").lower().strip()
        want_download = request.GET.get("download") == "1"
        name = _safe_name(request.GET.get("name") or "")  # opcional

        pdf = PREVIEW_DIR / f"{preview_id}.pdf"
        html = PREVIEW_DIR / f"{preview_id}.html"

        # escolhe arquivo
        path = None
        ctype = None

        if fmt == "pdf":
            if pdf.exists():
                path, ctype = pdf, "application/pdf"
            else:
                raise Http404("PDF não encontrado.")
        elif fmt == "html":
            if html.exists():
                path, ctype = html, "text/html; charset=utf-8"
            else:
                raise Http404("HTML não encontrado.")
        else:
            # default: tenta pdf, senão html
            if pdf.exists():
                path, ctype = pdf, "application/pdf"
            elif html.exists():
                path, ctype = html, "text/html; charset=utf-8"
            else:
                raise Http404("Preview não encontrado.")

        resp = FileResponse(open(path, "rb"), content_type=ctype)

        # força download quando pedido
        if want_download:
            filename = name or path.name
            resp["Content-Disposition"] = f'attachment; filename="{filename}"'

        return resp


@method_decorator(csrf_exempt, name="dispatch")
class DocxConfirmView(View):
    def post(self, request, *args, **kwargs):
        _ensure_preview_dir()
        payload = json.loads(request.body.decode("utf-8") or "{}")
        preview_id = (payload.get("preview_id") or "").strip()
        if not preview_id:
            return JsonResponse({"ok": False, "error": "preview_id ausente."}, status=400)

        for ext in ("pdf", "html"):
            p = PREVIEW_DIR / f"{preview_id}.{ext}"
            if p.exists():
                try:
                    p.unlink()
                except Exception:
                    pass

        return JsonResponse({"ok": True})