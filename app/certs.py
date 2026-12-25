"""证书到期监控模块（v2.3）

对配置的 TLS 端点发起一次握手读取服务端证书 notAfter，计算剩余天数；
快照保存在进程内供 WebUI API 读取；临期/过期/不可达时写告警日志，
同一目标每天最多告警一次（避免每个检测周期刷屏）。

设计边界：
- 只做「端口可达性 + 证书到期」探测。签发与部署是 acme.sh 的职责，
  本模块不碰；也不需要任何 SSH 凭据——统一以"对外服务握手视角"取证书。
- 证书解析只依赖标准库 ssl/socket，内置最小 DER 解码器提取 notAfter
  （不使用 ssl._ssl._test_decode_cert 私有 API，不落临时文件）。
- 握手不校验证书链（CERT_NONE），自签/部分链的服务同样纳入监控范围。
"""

import datetime
import socket
import ssl
import threading
import time

from app.core import log

# 进程内快照与并发锁（daemon 循环线程写、WebUI 线程读）
_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT: dict = {"checked_at": None, "enabled": False, "warn_days": 14, "results": []}

# 告警去重：target_key -> 上次告警日期（每天最多一条）
_ALERT_DATE_MAP: dict[str, str] = {}


def get_certs_config(config: dict) -> dict:
    """提取并规范化 [certs] 配置段。

    targets 元素统一为 {name, host, port, sni}：host 缺省用 name（自动 DNS 解析），
    sni 缺省用 name。port 缺省 443。
    """
    cfg = config.get("certs", {}) or {}
    targets = []
    for t in cfg.get("targets", []):
        name = (t.get("name") or "").strip()
        if not name:
            continue
        targets.append({
            "name": name,
            "host": t.get("host") or name,
            "port": int(t.get("port", 443)),
            "sni": t.get("sni") or name,
        })
    return {
        "enabled": bool(cfg.get("enabled", False)),
        "warn_days": int(cfg.get("warn_days", 14)),
        "check_interval": int(cfg.get("check_interval", 600)),
        "timeout": float(cfg.get("timeout", 8)),
        "targets": targets,
    }


# ============================================================
# 最小 DER 解码：从证书 DER 中提取 notAfter
# Certificate ::= SEQUENCE { tbsCertificate, signatureAlgorithm, signature }
# 定位 tbsCertificate 里「恰好包含两个时间类型子元素」的 SEQUENCE 即 validity。
# ============================================================

_UTC_TIME_TAG = 0x17      # UTCTime
_GENERALIZED_TAG = 0x18   # GeneralizedTime


def _read_tlv(data: bytes, offset: int) -> tuple[int, bytes, int]:
    """读取单个 DER TLV，返回 (tag, content, 下一元素偏移)。"""
    tag = data[offset]
    length_byte = data[offset + 1]
    if length_byte & 0x80:
        num_len_bytes = length_byte & 0x7F
        length = int.from_bytes(data[offset + 2:offset + 2 + num_len_bytes], "big")
        content_start = offset + 2 + num_len_bytes
    else:
        length = length_byte
        content_start = offset + 2
    return tag, data[content_start:content_start + length], content_start + length


def _iter_children(content: bytes):
    """遍历 DER 构造类型的直接子元素。"""
    offset = 0
    while offset < len(content):
        tag, child_content, next_offset = _read_tlv(content, offset)
        yield tag, child_content
        offset = next_offset


def _parse_time(tag: int, value: bytes) -> datetime.datetime:
    text = value.decode("ascii")
    fmt = "%y%m%d%H%M%SZ" if tag == _UTC_TIME_TAG else "%Y%m%d%H%M%SZ"
    return datetime.datetime.strptime(text, fmt).replace(tzinfo=datetime.timezone.utc)


def extract_not_after(der: bytes) -> datetime.datetime:
    """从证书 DER 中解码 notAfter（UTC 时区）。找不到 validity 抛 ValueError。"""
    cert_tag, cert_content, _ = _read_tlv(der, 0)
    if cert_tag != 0x30:
        raise ValueError("证书顶层不是 SEQUENCE")
    tbs_tag, tbs_content, _ = _read_tlv(cert_content, 0)
    if tbs_tag != 0x30:
        raise ValueError("tbsCertificate 不是 SEQUENCE")
    for tag, child in _iter_children(tbs_content):
        if tag != 0x30:
            continue
        times = [(t, v) for t, v in _iter_children(child) if t in (_UTC_TIME_TAG, _GENERALIZED_TAG)]
        # validity 特征：恰好两个时间元素且按惯例第一个是 notBefore
        if len(times) == 2 and len(list(_iter_children(child))) == 2:
            return _parse_time(*times[1])
    raise ValueError("未找到 validity/notAfter 字段")


# ============================================================
# 探测与状态分类
# ============================================================

def probe_target(target: dict, timeout: float = 8.0, warn_days: int = 14) -> dict:
    """对单个目标执行 TLS 握手并返回证书信息。

    返回字段：name/port/status(ok|warn|expired|error)/not_after/days_left/
    issuer/error。异常一律收敛为 status=error，不向上抛。
    """
    result = {
        "name": target["name"], "host": target["host"], "port": target["port"],
        "status": "error", "not_after": None, "days_left": None,
        "issuer": None, "error": None,
    }
    try:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE  # 只读到期能力，不做链校验
        with socket.create_connection((result["host"], result["port"]), timeout=timeout) as sock:
            with ctx.wrap_socket(sock, server_hostname=target["sni"]) as tls:
                der = tls.getpeercert(binary_form=True)
                issuer_pairs = tls.getpeercert() or {}
        not_after = extract_not_after(der)
        now = datetime.datetime.now(datetime.timezone.utc)
        days_left = (not_after - now).total_seconds() / 86400
        issuer_text = ", ".join("=".join(pair) for pair in issuer_pairs.get("issuer", []))
        result.update({
            "not_after": not_after.strftime("%Y-%m-%d %H:%M UTC"),
            "days_left": round(days_left),
            "issuer": issuer_text or None,
        })
        if days_left < 0:
            result["status"] = "expired"
        elif days_left <= warn_days:
            result["status"] = "warn"
        else:
            result["status"] = "ok"
    except Exception as e:  # 网络/握手失败都属于 error，保留原因文本
        result["error"] = f"{type(e).__name__}: {e}"
    return result


def run_check(config: dict, force_alert: bool = False) -> dict:
    """执行一轮全量证书检查，更新进程内快照并按需告警。

    force_alert=True 时忽略每日去重（WebUI 手动触发场景）。
    """
    cert_cfg = get_certs_config(config)
    warn_days = cert_cfg["warn_days"]
    results = [
        probe_target(target, timeout=cert_cfg["timeout"], warn_days=warn_days)
        for target in cert_cfg["targets"]
    ]

    snapshot = {
        "checked_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "enabled": True,
        "warn_days": warn_days,
        "results": results,
    }
    with _SNAPSHOT_LOCK:
        _SNAPSHOT.clear()
        _SNAPSHOT.update(snapshot)

    _maybe_alert(results, warn_days, force_alert)
    return snapshot


def get_snapshot() -> dict:
    """返回最近一轮检查快照（WebUI API 使用）。"""
    with _SNAPSHOT_LOCK:
        return dict(_SNAPSHOT)


# ============================================================
# 告警（按天去重）
# ============================================================

def _maybe_alert(results: list[dict], warn_days: int, force_alert: bool = False) -> None:
    """仅对 warn/expired/error 状态写日志告警；同目标每天至多一条。"""
    today = time.strftime("%Y-%m-%d")
    for r in results:
        if r["status"] == "ok":
            continue
        key = r["name"]
        if not force_alert and _ALERT_DATE_MAP.get(key) == today:
            continue
        _ALERT_DATE_MAP[key] = today
        if r["status"] == "expired":
            msg = f"[CERT][过期] {r['name']}:{r['port']} 证书已于 {r['not_after']} 过期，请立即续期！"
            action = "cert-expired"
        elif r["status"] == "warn":
            msg = f"[CERT][临期] {r['name']}:{r['port']} 证书剩余 {r['days_left']} 天到期（{r['not_after']}），阈值 {warn_days} 天"
            action = "cert-warn"
        else:
            msg = f"[CERT][不可达] {r['name']}:{r['port']} 探测失败: {r['error']}"
            action = "cert-error"
        log(msg)
        try:
            from app.models import add_log
            add_log(domain_id=f"cert:{r['name']}", record_name=r["name"],
                    action=action, message=msg)
        except Exception as e:  # DB 写失败不影响守护主流程
            log(f"[WARN] 证书告警入库失败（忽略）: {e}")
