#!/usr/bin/env python3
"""DDNS IPv6 后台守护进程（含 WebUI）

定时检测本机 IPv6 地址变化，通过 dnshe.com API 自动更新 AAAA 记录。
同时内嵌 WebUI 管理界面（子线程运行 uvicorn），
支持多域名配置，与 WebUI 共享配置文件和 SQLite 数据库。
"""

import sys
import time
import os
import threading

# 确保项目根目录在 path 中
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.core import load_config, check_and_update_domain, log, get_ipv6_address, get_ipv4_address, expand_domains
from app.models import add_log, upsert_domain_status


def start_webui(config: dict) -> None:
    """在子线程中启动 WebUI（同时监听 IPv4 和 IPv6）"""
    import socket

    web_cfg = config.get("web", {})
    host = web_cfg.get("host", "0.0.0.0")
    port = web_cfg.get("port", 5080)

    try:
        import uvicorn
        from app.webui import app

        # 创建 IPv6 socket（IPV6_V6ONLY=0 同时处理 IPv4 映射连接）
        sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        sock.bind(("::", port))
        sock.listen(2048)

        log(f"[INFO] WebUI 启动: http://[::]:{port} (IPv4+IPv6)")

        # 使用 uvicorn.Server 方式传入自定义 socket
        from uvicorn.config import Config
        from uvicorn.server import Server
        cfg = Config(app=app, log_level="warning")
        server = Server(cfg)
        server.run(sockets=[sock])
    except ImportError:
        log("[WARN] uvicorn 未安装，WebUI 不可用")
    except Exception as e:
        log(f"[ERROR] WebUI 启动失败: {e}")


def _dedup_domains(domains: list) -> list:
    """按 record_name（大小写不敏感）去重，防止重复配置导致反复创建/紊乱。

    2026-08-23 事故根因：env.toml 曾同时有 `napcat-Hilda` 与 `napcat-hilda`
    （仅大小写不同），守护进程对找不到 dnshe 记录的大写变体反复创建，
    刷爆 dnshe 写限流并制造脏数据。此函数保留每个 record_name 的第一个，
    其余禁用（enabled=false）并告警，避免重复配置再次引发反复创建。
    """
    seen: set[tuple[str, str]] = set()
    result: list = []
    for d in domains:
        # 去重基准 = 域名(小写) + 记录类型；同名不同 type（如 AAAA vs A）是正常的，不误删
        key = (d.get("record_name", "").lower(), d.get("record_type", ""))
        if key in seen:
            log(f"[WARN] 检测到重复域名配置: {d.get('record_name')} type={d.get('record_type')}（重名同类型），已自动禁用该重复项，请清理 env.toml")
            d["enabled"] = False
        else:
            seen.add(key)
        result.append(d)
    return result


def main() -> None:
    """主循环（双循环架构：快速检测 + 全量同步）"""
    log("=" * 50)
    log("DDNS IPv6 守护进程启动（含 WebUI）")

    config = load_config()
    daemon_cfg = config.get("daemon", {})
    # 父域名展开（v2.4）：[[domains]] × [[parent_domains]] 双写备份；无父域名配置时原样返回
    domains = _dedup_domains(expand_domains(config))

    # 在子线程中启动 WebUI
    webui_thread = threading.Thread(target=start_webui, args=(config,), daemon=True)
    webui_thread.start()
    log("[INFO] WebUI 子线程已启动")

    log(f"域名数量: {len(domains)}")
    full_check_interval = daemon_cfg.get("check_interval", 300)
    fast_check_interval = daemon_cfg.get("fast_check_interval", 10)
    # 强制全量兜底周期：超过该时长强制真查远端（防远端记录被外部改动/删除），
    # 期间若本机 IP 未变则跳过 API 调用，避免 dnshe 60次/分钟限流
    force_full_interval = daemon_cfg.get("force_full_interval", 1800)
    log(f"快速检测间隔: {fast_check_interval} 秒")
    log(f"全量同步间隔: {full_check_interval} 秒")
    log(f"强制全量周期: {force_full_interval} 秒")
    log("=" * 50)

    # 记录每个域名的上次同步结果（domain_id -> (ip, status)）
    last_sync_map: dict[str, tuple[str, str]] = {}
    # 记录本机当前 IPv6 地址（快速检测用）
    last_local_ipv6: str | None = None
    last_full_check_time = 0.0
    # 下次强制全量的时间点（启动首轮即强制）
    force_full_until = 0.0
    # 证书到期监控：独立计时（v2.3），与 DNS 循环节奏互不影响
    from app.certs import get_certs_config, get_snapshot, run_check
    cert_cfg = get_certs_config(config)
    last_cert_check_time = 0.0  # 0 使首轮循环立即执行一次检查
    if cert_cfg["enabled"]:
        log(f"[INFO] 证书到期监控已启用: {len(cert_cfg['targets'])} 个目标，间隔 {cert_cfg['check_interval']} 秒，临期阈值 {cert_cfg['warn_days']} 天")
    else:
        log("[INFO] 证书到期监控未启用（config/env.toml [certs].enabled）")

    # 本机直连（local_access，v2.5）：独立计时，与 DNS / 证书循环互不影响
    from app.local_access import get_local_access_config, apply as apply_local_access
    la_cfg = get_local_access_config(config)
    last_local_access_time = 0.0  # 0 使首轮循环立即执行一次 apply
    if la_cfg["enabled"]:
        log(f"[INFO] 本机直连（local_access）已启用: {len(la_cfg['services'])} 个站点，间隔 {la_cfg['check_interval']} 秒，forwarded_for={la_cfg['forwarded_for']}")
    else:
        log("[INFO] 本机直连（local_access）未启用（config/env.toml [local_access].enabled），仍周期检查以清理残留")

    # 启动时立即执行一次全量同步（首轮强制）
    log("[INFO] 启动时执行首次全量同步检查（强制）")
    for domain_cfg in domains:
        domain_id = domain_cfg.get("id", domain_cfg["record_name"])
        if not domain_cfg.get("enabled", True):
            continue
        try:
            result = check_and_update_domain(config, domain_cfg)
            _handle_result(result, domain_id, last_sync_map)
        except Exception as e:
            log(f"[ERROR] 域名 {domain_cfg.get('record_name', '?')} 处理异常: {e}")
            add_log(domain_id=domain_id, record_name=domain_cfg.get("record_name", ""),
                    action="error", message=str(e))
            upsert_domain_status(domain_id=domain_id,
                                 record_name=domain_cfg.get("record_name", ""), status="error")
    last_full_check_time = time.time()
    force_full_until = time.time() + force_full_interval
    from app.models import save_last_full_check_time
    save_last_full_check_time(last_full_check_time)

    while True:
        try:
            # 热加载配置
            config = load_config()
            # 父域名展开（v2.4）：热加载同样走展开层，改 env.toml 即时生效
            domains = _dedup_domains(expand_domains(config))
            daemon_cfg = config.get("daemon", {})
            full_check_interval = daemon_cfg.get("check_interval", 300)
            fast_check_interval = daemon_cfg.get("fast_check_interval", 10)
            now = time.time()

            # ===== 快速检测：只查本机 IPv6 是否变化 =====
            interface = config.get("network", {}).get("interface", "")
            current_local_ipv6 = get_ipv6_address(interface)

            if current_local_ipv6 and current_local_ipv6 != last_local_ipv6:
                log(f"[INFO] 检测到本机 IPv6 地址变化: {last_local_ipv6} → {current_local_ipv6}，立即更新远端")
                last_local_ipv6 = current_local_ipv6
                last_full_check_time = now  # 重置全量检查计时器

                # 立即更新所有启用的域名
                for domain_cfg in domains:
                    domain_id = domain_cfg.get("id", domain_cfg["record_name"])
                    if not domain_cfg.get("enabled", True):
                        continue
                    try:
                        result = check_and_update_domain(config, domain_cfg)
                        _handle_result(result, domain_id, last_sync_map)
                    except Exception as e:
                        log(f"[ERROR] 域名 {domain_cfg.get('record_name', '?')} 处理异常: {e}")
                        add_log(domain_id=domain_id, record_name=domain_cfg.get("record_name", ""),
                                action="error", message=str(e))
                        upsert_domain_status(domain_id=domain_id,
                                             record_name=domain_cfg.get("record_name", ""), status="error")
            elif current_local_ipv6 is None:
                log("[WARN] 无法获取本机 IPv6 地址")
            else:
                # 地址未变化，记录首次获取的地址
                if last_local_ipv6 is None:
                    last_local_ipv6 = current_local_ipv6

            # ===== 全量同步：定期查询远端确保一致性（IP 未变则跳过 API） =====
            if now - last_full_check_time >= full_check_interval:
                force = now >= force_full_until
                if force:
                    log(f"[INFO] 执行强制全量同步检查（兜底校验远端，周期 {force_full_interval} 秒）")
                    force_full_until = now + force_full_interval
                else:
                    log(f"[INFO] 执行全量同步检查（间隔 {full_check_interval} 秒，IP 未变跳过 API）")
                last_full_check_time = now
                from app.models import save_last_full_check_time
                save_last_full_check_time(last_full_check_time)

                # IPv4 目标 IP 缓存（全量同步一轮只查一次外部服务，避免重复请求）
                cached_ipv4: str | None = None

                for domain_cfg in domains:
                    domain_id = domain_cfg.get("id", domain_cfg["record_name"])
                    if not domain_cfg.get("enabled", True):
                        continue

                    # 优化：非强制轮次且上次同步成功且 IP 未变 → 跳过远端 API 调用
                    if not force:
                        prev_ip, prev_status = last_sync_map.get(domain_id, (None, None))
                        # 按记录类型取当前目标 IP：A 记录用 IPv4，其余用 IPv6
                        if domain_cfg.get("record_type", "AAAA") == "A":
                            if cached_ipv4 is None:
                                cached_ipv4 = get_ipv4_address()
                            target_ip = cached_ipv4
                        else:
                            target_ip = current_local_ipv6
                        if prev_status == "ok" and prev_ip == target_ip:
                            continue

                    try:
                        result = check_and_update_domain(config, domain_cfg)
                        _handle_result(result, domain_id, last_sync_map)
                    except Exception as e:
                        log(f"[ERROR] 域名 {domain_cfg.get('record_name', '?')} 处理异常: {e}")
                        add_log(domain_id=domain_id, record_name=domain_cfg.get("record_name", ""),
                                action="error", message=str(e))
                        upsert_domain_status(domain_id=domain_id,
                                             record_name=domain_cfg.get("record_name", ""), status="error")

            # ===== 证书到期监控：按 [certs].check_interval 独立周期执行 =====
            cert_cfg = get_certs_config(config)  # 随主循环一起热加载
            if cert_cfg["enabled"] and now - last_cert_check_time >= cert_cfg["check_interval"]:
                last_cert_check_time = now
                try:
                    run_check(config)
                    bad = [r for r in get_snapshot()["results"] if r["status"] != "ok"]
                    if bad:
                        log(f"[INFO] 证书检查完成: {len(bad)}/{len(cert_cfg['targets'])} 个目标需要关注（详见上方 [CERT] 告警）")
                    else:
                        log(f"[INFO] 证书检查完成: {len(cert_cfg['targets'])} 个目标全部正常")
                except Exception as e:
                    # 探测失败不影响 DNS 主流程，下个周期重试
                    log(f"[ERROR] 证书检查异常（不影响 DDNS 主流程）: {e}")

            # ===== 本机直连（local_access）：按 [local_access].check_interval 独立周期执行 =====
            # 注意：enabled=false 也要周期调用 apply（负责清理 hosts 区块与 nginx 生成文件）
            la_cfg = get_local_access_config(config)  # 随主循环一起热加载
            if now - last_local_access_time >= la_cfg["check_interval"]:
                last_local_access_time = now
                try:
                    apply_local_access(config)
                except Exception as e:
                    # 失败不影响 DNS 主流程，下个周期重试
                    log(f"[LOCAL] 应用异常（不影响 DDNS 主流程）: {e}")

            time.sleep(fast_check_interval)

        except Exception as e:
            log(f"[ERROR] 主循环异常: {e}")
            time.sleep(60)


def _handle_result(result: dict, domain_id: str, last_sync_map: dict) -> None:
    """处理单个域名的检测结果（记录日志、更新状态）

    last_sync_map: domain_id -> (ip, status)，供全量同步跳过判断用
    """
    if result["action"] == "skip" and last_sync_map.get(domain_id, (None, None))[0] == result["new_ip"]:
        upsert_domain_status(
            domain_id=result["domain_id"],
            record_name=result["record_name"],
            current_ip=result["new_ip"],
            status="ok",
            is_update=False,
        )
    else:
        add_log(
            domain_id=result["domain_id"],
            record_name=result["record_name"],
            action=result["action"],
            old_ip=result["old_ip"],
            new_ip=result["new_ip"],
            message=result["message"],
        )
        upsert_domain_status(
            domain_id=result["domain_id"],
            record_name=result["record_name"],
            current_ip=result["new_ip"],
            status="ok" if result["action"] in ("create", "update", "skip") else "error",
            is_update=(result["action"] in ("create", "update")),
        )
    if result["new_ip"]:
        last_sync_map[domain_id] = (result["new_ip"], "ok" if result["action"] in ("create", "update", "skip") else "error")


if __name__ == "__main__":
    main()
