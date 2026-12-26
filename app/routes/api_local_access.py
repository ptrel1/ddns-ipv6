"""本机直连（local_access）REST API（v2.5）"""

from fastapi import APIRouter, Request, HTTPException
from app.auth import require_auth
from app.core import load_config, save_config, log
from app.local_access import (
    get_local_access_config,
    get_snapshot,
    render_hosts_block,
    render_nginx,
    all_domains,
    apply as apply_local_access,
)

router = APIRouter(prefix="/api", tags=["local-access"])


def _get_config(request: Request) -> dict:
    """获取当前配置"""
    return request.app.state.config


def _reload_config(request: Request) -> dict:
    """重新加载配置并更新 app state"""
    config = load_config()
    request.app.state.config = config
    return config


@router.get("/local-access")
async def get_local_access(request: Request):
    """返回本机直连配置、最近一次 apply 快照与 hosts / nginx 渲染预览"""
    require_auth(request, _get_config(request))
    config = _reload_config(request)
    cfg = get_local_access_config(config)
    domains = all_domains(cfg["services"], cfg["hosts_only"])
    return {
        "enabled": cfg["enabled"],
        "check_interval": cfg["check_interval"],
        "forwarded_for": cfg["forwarded_for"],
        "hosts_file": cfg["hosts_file"],
        "nginx_conf": cfg["nginx_conf"],
        "nginx_reload": cfg["nginx_reload"],
        "lan_dns_hosts": cfg["lan_dns_hosts"],
        "lan_dns_pidfile": cfg["lan_dns_pidfile"],
        "lan_ip": cfg["lan_ip"],
        "services": cfg["services"],
        "hosts_only": cfg["hosts_only"],
        "last": get_snapshot(),
        "hosts_block": render_hosts_block(domains),
        "nginx_conf_text": render_nginx(cfg, cfg["services"]),
    }


@router.post("/local-access/toggle")
async def toggle_local_access(request: Request):
    """开启/关闭本机直连：写回 env.toml 的 [local_access].enabled，并立即 apply"""
    require_auth(request, _get_config(request))
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="请求体必须是 JSON")

    if not isinstance(body, dict) or not isinstance(body.get("enabled"), bool):
        raise HTTPException(status_code=400, detail="缺少必填布尔字段: enabled")
    enabled = body["enabled"]

    config = _reload_config(request)
    local_cfg = config.get("local_access")
    if not isinstance(local_cfg, dict):
        local_cfg = {}
        config["local_access"] = local_cfg
    local_cfg["enabled"] = enabled
    save_config(config)
    request.app.state.config = config

    log(f"[LOCAL] WebUI 切换 local_access.enabled = {str(enabled).lower()}")

    try:
        result = apply_local_access(config)
    except Exception as e:
        log(f"[LOCAL] [ERROR] 切换后应用异常: {e}")
        result = {"enabled": enabled, "error": f"{type(e).__name__}: {e}"}

    return {
        "success": not bool(result.get("error")),
        "enabled": enabled,
        "result": result,
    }
