"""证书到期监控 REST API（v2.3）"""

from fastapi import APIRouter, Request
from app.auth import require_auth
from app.certs import get_snapshot, run_check

router = APIRouter(prefix="/api", tags=["certs"])


@router.get("/certs")
async def get_certs(request: Request):
    """返回最近一轮证书检查快照（守护进程周期刷新）。"""
    require_auth(request, request.app.state.config)
    return get_snapshot()


@router.post("/certs/check")
async def trigger_check(request: Request):
    """手动触发一轮即时检查（忽略每日告警去重，强制写临期日志）。"""
    require_auth(request, request.app.state.config)
    return run_check(request.app.state.config, force_alert=True)
