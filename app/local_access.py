"""本机直连（local_access）模块（v2.5）

由 ddns-ipv6 守护进程周期维护两件事（配置驱动、幂等、可关闭）：

1. /etc/hosts 托管区块：把配置的域名指向 127.0.0.1（只改本模块标记的区块，
   其它手写条目一字不动）；
2. 本机 nginx 生成文件（缺省 /etc/nginx/conf.d/ddns-local.conf）：443 终止 TLS
   并反代到本机 127.0.0.1:308x，让本机访问域名时跳过 frp / 中转机。

安全边界：
- 写 nginx 生成文件前先备份旧内容（内存 + <path>.bak）；`nginx -t` 失败立即回滚
  并记 [LOCAL] 错误日志，不 reload；hosts 若已改也一并回滚，避免域名指到
  127.0.0.1 却没有 443 站点。
- enabled = false 时做清理：删除 hosts 标记区块、删除 nginx 生成文件并 reload。
- 内容没变不写盘、不 reload；进程内快照（_SNAPSHOT）供 WebUI API 读取。

⚠️ forwarded_for 不能是 127.0.0.1：dsh-postapi-bridge 用 XFF 末跳 IP 做登录
会话的 IP/24 指纹，用回环地址会让「本地登录会话」和「公网登录会话」互相踢。
"""

import os
import subprocess
import shutil
import tempfile
import threading
import time

from app.core import log

HOSTS_START = "# >>> ddns-ipv6 local-hosts >>>"
HOSTS_END = "# <<< ddns-ipv6 local-hosts <<<"

# 进程内快照与并发锁（daemon 循环线程写、WebUI 线程读）
_SNAPSHOT_LOCK = threading.Lock()
_SNAPSHOT: dict = {
    "applied_at": None,
    "enabled": False,
    "hosts_file": None,
    "nginx_conf": None,
    "hosts_changed": False,
    "nginx_changed": False,
    "rolled_back": False,
    "reloaded": False,
    "nginx_test": None,
    "error": None,
    "domains": [],
    "services": [],
}

# 日志去重：只在状态签名变化时打一条，避免 30s 周期刷屏（错误也去重）
_LAST_SUMMARY_KEY: str | None = None


# ============================================================
# 配置规范化
# ============================================================

def get_local_access_config(config: dict) -> dict:
    """提取并规范化 [local_access] 配置段（风格同 app/certs.py:get_certs_config）。

    services 元素统一为 {domains, upstream, cert, key}；缺 domains 或 upstream 的
    服务项跳过。字段缺省：enabled=false、check_interval=30、
    hosts_file=/etc/hosts、nginx_conf=/etc/nginx/conf.d/ddns-local.conf、
    nginx_reload=true、forwarded_for=127.0.0.1。
    """
    cfg = config.get("local_access", {}) or {}

    raw_services = cfg.get("services", []) or []
    services = []
    for s in raw_services:
        if not isinstance(s, dict):
            continue
        raw_domains = s.get("domains", []) or []
        if isinstance(raw_domains, str):
            raw_domains = [raw_domains]
        domains = []
        for d in raw_domains:
            d = str(d).strip().rstrip(".").lower()
            if d and d not in domains:
                domains.append(d)
        upstream = str(s.get("upstream") or "").strip()
        if not domains or not upstream:
            continue
        services.append({
            "domains": domains,
            "upstream": upstream,
            "cert": str(s.get("cert") or "").strip(),
            "key": str(s.get("key") or "").strip(),
        })

    # hosts_only（v2.5.1）：只把域名写进 hosts 区块（指向 127.0.0.1），不生成 nginx server。
    # 用于「本机 nginx 已有该域名站点」的场景——再生成 server 会 server_name 冲突。
    raw_hosts_only = cfg.get("hosts_only", []) or []
    hosts_only = []
    for entry in raw_hosts_only:
        if isinstance(entry, str):
            raw_domains = [entry]
        elif isinstance(entry, dict):
            raw_domains = entry.get("domains", []) or []
            if isinstance(raw_domains, str):
                raw_domains = [raw_domains]
        else:
            continue
        domains = []
        for d in raw_domains:
            d = str(d).strip().rstrip(".").lower()
            if d and d not in domains:
                domains.append(d)
        if domains:
            hosts_only.append({"domains": domains})

    try:
        check_interval = int(cfg.get("check_interval", 30))
    except (TypeError, ValueError):
        check_interval = 30
    if check_interval <= 0:
        check_interval = 30

    return {
        "enabled": bool(cfg.get("enabled", False)),
        "check_interval": check_interval,
        "hosts_file": str(cfg.get("hosts_file") or "/etc/hosts"),
        "nginx_conf": str(cfg.get("nginx_conf") or "/etc/nginx/conf.d/ddns-local.conf"),
        "nginx_reload": bool(cfg.get("nginx_reload", True)),
        "forwarded_for": str(cfg.get("forwarded_for") or "127.0.0.1").strip() or "127.0.0.1",
        "services": services,
        "hosts_only": hosts_only,
    }


def all_domains(services: list, hosts_only: list | None = None) -> list:
    """按配置顺序展平所有域名并去重（services + hosts_only）。"""
    domains = []
    for group in list(services or []) + list(hosts_only or []):
        for d in group.get("domains", []):
            if d not in domains:
                domains.append(d)
    return domains


# ============================================================
# 渲染
# ============================================================

def render_hosts_block(domains: list) -> str:
    """渲染 hosts 托管区块（不放行尾换行，写入时由是否追加到文件末尾决定）。"""
    uniq = []
    for d in domains or []:
        d = str(d).strip()
        if d and d not in uniq:
            uniq.append(d)
    if not uniq:
        return ""
    return "\n".join([HOSTS_START, "127.0.0.1 " + " ".join(uniq), HOSTS_END])


def render_nginx(conf: dict, services: list) -> str:
    """渲染本机 nginx 生成文件内容（逐字节确定，不含时间戳，便于幂等比较）。"""
    ff = conf.get("forwarded_for") or "127.0.0.1"

    lines = [
        "# 本文件由 ddns-ipv6 守护进程自动生成（[local_access]），请勿手工修改，改动会被覆盖。",
        "# 关闭方式：在 config/env.toml 设 [local_access].enabled = false，守护进程会删除本文件。",
        "",
        "map $http_upgrade $connection_upgrade {",
        "    default upgrade;",
        "    '' close;",
        "}",
    ]

    for svc in services or []:
        domain_list = list(svc.get("domains", []))
        if not domain_list:
            continue
        server_name = " ".join(domain_list)
        lines.extend([
            "",
            f"# {' '.join(domain_list)} → {svc.get('upstream', '')}",
            "server {",
            "    listen 443 ssl;",
            "    listen [::]:443 ssl;",
            f"    server_name {server_name};",
            "",
            f"    ssl_certificate {svc.get('cert', '')};",
            f"    ssl_certificate_key {svc.get('key', '')};",
            "",
            "    client_max_body_size 50m;",
            "    proxy_read_timeout 86400s;",
            "    proxy_send_timeout 86400s;",
            "    proxy_buffering off;",
            "",
            "    location / {",
            f"        proxy_pass {svc.get('upstream', '')};",
            "        proxy_http_version 1.1;",
            "        proxy_set_header Host $http_host;",
            "        proxy_set_header Upgrade $http_upgrade;",
            "        proxy_set_header Connection $connection_upgrade;",
            f"        proxy_set_header X-Real-IP {ff};",
            f"        proxy_set_header X-Forwarded-For {ff};",
            "        proxy_set_header X-Forwarded-Proto https;",
            "    }",
            "}",
            "",
            "server {",
            "    listen 80;",
            "    listen [::]:80;",
            f"    server_name {server_name};",
            "    return 301 https://$host$request_uri;",
            "}",
        ])

    lines.append("")
    return "\n".join(lines)


# ============================================================
# 文件读写（原子 + 保留其它内容）
# ============================================================

def _read_text(path: str) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="surrogateescape") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _atomic_write(path: str, content: str, mode: int | None = None) -> None:
    """同目录临时文件 + os.replace 原子写；mode 省略则沿用原文件权限（新文件 644）。"""
    directory = os.path.dirname(path) or "."
    fd, tmp_path = tempfile.mkstemp(prefix=".ddns-local-", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())

        target_mode = mode
        try:
            st = os.stat(path)
            if target_mode is None:
                target_mode = st.st_mode & 0o777
            try:
                os.chown(tmp_path, st.st_uid, st.st_gid)
            except OSError:
                pass
        except FileNotFoundError:
            if target_mode is None:
                target_mode = 0o644
            try:
                os.chown(tmp_path, 0, 0)
            except OSError:
                pass

        os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _replace_hosts_block(text: str, block: str | None) -> str:
    """用 block 替换标记区块（block=None 表示删除区块），区块外的行一字不动。

    - 区块已存在：整段（含两行标记）替换；block=None 时删除整段；
    - 区块不存在：block 追加到文件末尾（确保前面有换行），block=None 原样返回；
    - 只有开始标记、没有结束标记（异常残留）：从开始标记到文件末尾视为区块。
    """
    lines = text.splitlines(keepends=True)
    start = end = None
    for i, line in enumerate(lines):
        if line.strip() == HOSTS_START:
            start = i
            for j in range(i + 1, len(lines)):
                if lines[j].strip() == HOSTS_END:
                    end = j
                    break
            break

    block_lines = [] if block is None else [ln + "\n" for ln in block.split("\n")]

    if start is not None:
        if end is None:
            end = len(lines) - 1
        return "".join(lines[:start] + block_lines + lines[end + 1:])

    if block is None:
        return text

    prefix = text
    if prefix and not prefix.endswith("\n"):
        prefix += "\n"
    return prefix + "".join(block_lines)


# ============================================================
# nginx 命令
# ============================================================

def _nginx_bin() -> str:
    path = shutil.which("nginx")
    if path:
        return path
    for candidate in ("/usr/sbin/nginx", "/usr/bin/nginx", "/usr/local/nginx/sbin/nginx"):
        if os.path.exists(candidate):
            return candidate
    return "nginx"


def _run_nginx(args: list, timeout: float = 15) -> subprocess.CompletedProcess:
    return subprocess.run([_nginx_bin(), *args], capture_output=True, text=True, timeout=timeout)


def _tail_error(res: subprocess.CompletedProcess) -> str:
    text = (res.stderr or res.stdout or "").strip()
    if not text:
        return f"returncode={res.returncode}"
    return text.splitlines()[-1]


# ============================================================
# 应用（守护进程周期调用 / WebUI 切换后立即调用）
# ============================================================

def apply(config: dict) -> dict:
    """按配置同步 hosts 区块与本机 nginx 生成文件；幂等，失败回滚并记日志。"""
    global _LAST_SUMMARY_KEY

    conf = get_local_access_config(config)
    enabled = conf["enabled"]
    services = conf["services"]
    hosts_only = conf["hosts_only"]
    domains = all_domains(services, hosts_only)
    hosts_file = conf["hosts_file"]
    nginx_conf = conf["nginx_conf"]

    status = {
        "applied_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "enabled": enabled,
        "hosts_file": hosts_file,
        "nginx_conf": nginx_conf,
        "hosts_changed": False,
        "nginx_changed": False,
        "rolled_back": False,
        "reloaded": False,
        "nginx_test": None,
        "error": None,
        "domains": domains,
        "services": services,
        "hosts_only": hosts_only,
    }

    try:
        # ---------- 0. 启用前预检：证书缺失就不动任何文件 ----------
        if enabled:
            if not services and not hosts_only:
                raise RuntimeError("已启用但未配置 [[local_access.services]] 或 [[local_access.hosts_only]]")
            missing = []
            for svc in services:
                for path in (svc["cert"], svc["key"]):
                    if not path or not os.path.isfile(path):
                        missing.append(path or "(空)")
            if missing:
                raise RuntimeError("证书/私钥文件不存在: " + ", ".join(sorted(set(missing))))
            if conf["forwarded_for"] in ("127.0.0.1", "::1", "localhost"):
                log(
                    f"[LOCAL] [WARN] forwarded_for={conf['forwarded_for']} 是回环地址，"
                    "dsh 会话 IP 指纹会与公网访问互相踢（建议设为局域网 IP，如 192.168.31.133）"
                )

        cur_hosts = _read_text(hosts_file)
        if cur_hosts is None:
            if enabled:
                raise RuntimeError(f"hosts 文件不存在: {hosts_file}")
            cur_hosts = ""

        cur_nginx = _read_text(nginx_conf)

        # ---------- 1. /etc/hosts 托管区块 ----------
        block = render_hosts_block(domains) if enabled else None
        desired_hosts = _replace_hosts_block(cur_hosts, block)
        if desired_hosts != cur_hosts:
            try:
                _atomic_write(hosts_file, desired_hosts)
                status["hosts_changed"] = True
            except Exception as e:
                status["error"] = f"写 hosts 失败: {hosts_file}: {e}"

        # ---------- 2. nginx 生成文件 ----------
        action = None  # "write" | "delete" | None
        if enabled and services:
            desired_nginx = render_nginx(conf, services)
            if cur_nginx != desired_nginx:
                action = "write"
        else:
            # 关闭，或只剩 hosts_only（无本站 nginx 站点）→ 不该存在生成文件
            if cur_nginx is not None:
                action = "delete"

        if action == "write":
            backup_path = nginx_conf + ".bak"
            try:
                if cur_nginx is not None:
                    _atomic_write(backup_path, cur_nginx, mode=0o644)
                _atomic_write(nginx_conf, render_nginx(conf, services), mode=0o644)
                status["nginx_changed"] = True
            except Exception as e:
                status["error"] = f"写 nginx 配置失败: {nginx_conf}: {e}"
                # 写盘失败也回滚一次（防止半写状态残留）
                try:
                    if cur_nginx is not None:
                        _atomic_write(nginx_conf, cur_nginx, mode=0o644)
                    else:
                        try:
                            os.unlink(nginx_conf)
                        except FileNotFoundError:
                            pass
                    status["rolled_back"] = True
                except Exception:
                    pass
                status["nginx_changed"] = False
                action = None

        elif action == "delete":
            try:
                os.unlink(nginx_conf)
                status["nginx_changed"] = True
                # 清掉上一次的备份文件（真正关闭，不留残留）
                try:
                    os.unlink(nginx_conf + ".bak")
                except FileNotFoundError:
                    pass
            except FileNotFoundError:
                action = None
            except Exception as e:
                status["error"] = f"删除 nginx 配置失败: {nginx_conf}: {e}"
                action = None

        # ---------- 3. 语法检查 / 回滚 / reload ----------
        if action is not None and status["nginx_changed"]:
            try:
                test_res = _run_nginx(["-t"])
            except Exception as e:
                test_res = None
                test_err = f"{type(e).__name__}: {e}"
            else:
                test_err = "" if test_res.returncode == 0 else _tail_error(test_res)

            if test_res is not None and test_res.returncode == 0:
                status["nginx_test"] = "ok"
            else:
                # 回滚 nginx 生成文件（写入失败/删除失败都恢复到改前内容）
                restored = True
                try:
                    if cur_nginx is not None:
                        _atomic_write(nginx_conf, cur_nginx, mode=0o644)
                    else:
                        try:
                            os.unlink(nginx_conf)
                        except FileNotFoundError:
                            pass
                except Exception as re_err:
                    restored = False
                    test_err += f"（回滚失败: {re_err}）"
                status["rolled_back"] = True
                status["nginx_test"] = f"failed: {test_err}"
                status["nginx_changed"] = False
                prev_error = status["error"]
                status["error"] = f"nginx -t 失败，已回滚 {nginx_conf}: {test_err}"
                if prev_error:
                    status["error"] = f"{prev_error}；{status['error']}"
                # hosts 若本轮已改，一并回滚，避免域名指到 127.0.0.1 却没有 443 站点
                if status["hosts_changed"] and restored:
                    try:
                        _atomic_write(hosts_file, cur_hosts)
                        status["hosts_changed"] = False
                    except Exception as he:
                        status["error"] += f"（hosts 回滚失败: {he}）"

            if status["nginx_test"] == "ok" and conf["nginx_reload"]:
                try:
                    reload_res = _run_nginx(["-s", "reload"])
                    if reload_res.returncode == 0:
                        status["reloaded"] = True
                    else:
                        msg = _tail_error(reload_res)
                        prev_error = status["error"]
                        status["error"] = f"nginx reload 失败: {msg}"
                        if prev_error:
                            status["error"] = f"{prev_error}；{status['error']}"
                except Exception as e:
                    prev_error = status["error"]
                    status["error"] = f"nginx reload 异常: {e}"
                    if prev_error:
                        status["error"] = f"{prev_error}；{status['error']}"

    except Exception as e:
        # 预检失败等：本轮此前未写任何文件；若 hosts 已写则回滚，避免留下半套状态
        status["error"] = f"{type(e).__name__}: {e}"
        if status["hosts_changed"] and locals().get("cur_hosts") is not None:
            try:
                _atomic_write(hosts_file, locals()["cur_hosts"])
                status["hosts_changed"] = False
                status["rolled_back"] = True
            except Exception as he:
                status["error"] += f"（hosts 回滚失败: {he}）"

    # ---------- 4. 日志（状态签名变化才打，避免周期刷屏） ----------
    key = repr((
        enabled,
        len(domains),
        len(services),
        status["hosts_changed"],
        status["nginx_changed"],
        status["rolled_back"],
        status["reloaded"],
        status["error"],
    ))
    if key != _LAST_SUMMARY_KEY:
        _LAST_SUMMARY_KEY = key
        if status["error"]:
            log(f"[LOCAL] [ERROR] {status['error']}")
        elif status["hosts_changed"] or status["nginx_changed"] or status["reloaded"]:
            log(
                f"[LOCAL] 应用完成: enabled={enabled}, 域名={len(domains)}, "
                f"hosts_changed={status['hosts_changed']}, nginx_changed={status['nginx_changed']}, "
                f"reloaded={status['reloaded']}"
            )
        elif enabled:
            log(
                f"[LOCAL] 状态正常（已启用）: {len(domains)} 个域名直连 127.0.0.1，"
                f"{len(services)} 个本地 nginx 站点，{len(hosts_only)} 组 hosts_only，无变化"
            )
        else:
            log("[LOCAL] 状态正常（已关闭）: 未托管 hosts 区块与 nginx 生成文件")

    # ---------- 5. 快照 ----------
    with _SNAPSHOT_LOCK:
        _SNAPSHOT.clear()
        _SNAPSHOT.update(status)
    return status


def get_snapshot() -> dict:
    """返回最近一次 apply 的状态快照（WebUI API 使用）。"""
    with _SNAPSHOT_LOCK:
        snap = dict(_SNAPSHOT)
        snap["domains"] = list(snap.get("domains") or [])
        snap["services"] = list(snap.get("services") or [])
        snap["hosts_only"] = list(snap.get("hosts_only") or [])
        return snap
