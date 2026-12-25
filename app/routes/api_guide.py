"""证书知识指南 API（v2.3.1）：弹窗与独立页共用同一份 Markdown 来源"""

import os
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from app.auth import require_auth

router = APIRouter(prefix="/api", tags=["certs"])

# 文档路径与 pages.py 的 /certs-guide 保持一致（单一事实来源）
_GUIDE_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "doc", "guide", "certs-guide.md",
)


@router.get("/certs-guide")
async def get_certs_guide(request: Request):
    """返回证书指南的 HTML 内容（服务端渲染 Markdown，前端弹窗直接注入）。"""
    require_auth(request, request.app.state.config)
    try:
        import markdown
        with open(_GUIDE_PATH, "r", encoding="utf-8") as f:
            html_content = markdown.markdown(
                f.read(),
                extensions=["fenced_code", "codehilite", "tables"],
            )
    except Exception as e:
        return JSONResponse({"error": f"文档加载失败: {e}"}, status_code=500)
    return {"html": html_content}
