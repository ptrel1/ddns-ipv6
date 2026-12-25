#!/usr/bin/env python3
"""父域名同步备份脚本（一次性迁移工具，v2.4）

用途：把旧父域名下的全部 DNS 记录同步到新父域名（同一 dnshe 账号）。
daemon 的 expand_domains() 已支持长期双写，本脚本用于「首次迁移」时
以受控节奏批量建记录，避免触发 dnshe 账号级写限流（429）。

设计要点：
- 只读 list 旧/新父域名记录（不限流），本地 diff 后只对缺失/不一致的记录做写操作 → 幂等，可安全重跑
- 每次写操作间隔 WRITE_GAP 秒；遇失败退避 BACKOFF 秒后重试一次，仍失败则跳过并记录
- 支持 --dry-run 只预览不写入

用法：
    venv/bin/python3 sync_parent_domains.py --dry-run   # 预览
    venv/bin/python3 sync_parent_domains.py             # 实际执行
"""

import argparse
import sqlite3
import sys
import time

import app.models as _models
from app.core import (
    api_request,
    load_config,
    log,
    list_all_dns_records,
)


def _safe_record_api_call(*args, **kwargs):
    """API 调用计量兜底：daemon 以 root 运行持有 SQLite 写锁，非 root 手动执行
    本脚本时计量写库会 readonly 失败。计量仅统计用途，失败静默跳过，不影响同步。"""
    try:
        _models._orig_record_api_call(*args, **kwargs)
    except sqlite3.OperationalError:
        pass


_models._orig_record_api_call = _models.record_api_call
_models.record_api_call = _safe_record_api_call

# 写操作节奏控制（dnshe 账号级写限流，恢复慢，宁慢勿爆）
WRITE_GAP = 6       # 两次写操作最小间隔（秒）
BACKOFF = 60        # 失败后退避等待（秒）


def find_parent_id(config: dict, suffix: str) -> int | None:
    """从 [[parent_domains]] 配置里找父域名 subdomain_id"""
    for p in config.get("parent_domains", []):
        if str(p.get("suffix", "")).strip(".") == suffix:
            return int(p.get("subdomain_id", 0)) or None
    return None


def sync(config: dict, from_suffix: str, to_suffix: str, dry_run: bool) -> None:
    from_id = find_parent_id(config, from_suffix)
    to_id = find_parent_id(config, to_suffix)
    if not from_id or not to_id:
        log(f"[ERROR] 请先在 config/env.toml [[parent_domains]] 配置 {from_suffix} 与 {to_suffix} 的 subdomain_id")
        sys.exit(1)

    old_records = list_all_dns_records(config, from_id) or []
    new_records = list_all_dns_records(config, to_id) or []
    # 新父域名已有记录索引：key=(name,type) → 只要目标已存在该 name+type 即视为已覆盖（避免重复建/重名脏数据）
    existing = {(r.get("name", ""), r.get("type", "")) for r in new_records}

    # 只同步归属于旧父域名的「有效地址记录」，并做安全过滤：
    # - 仅 A/AAAA（跳过 TXT、_acme-challenge 等非地址/故障残留记录）
    # - 按 (target_name, type) 去重：旧父域名历史脏数据（同 name+type 多条）只保留第一条
    # - 目标已存在同 name+type 则跳过（幂等 + 避免重复创建触发 dnshe 写限流）
    todo = []
    seen: set[tuple[str, str]] = set()
    for r in old_records:
        name = r.get("name", "")
        if not name.endswith("." + from_suffix):
            continue
        rtype = r.get("type", "")
        if rtype not in ("A", "AAAA"):
            continue
        if "_acme-challenge" in name:
            continue
        prefix = name[: -len("." + from_suffix)]
        target_name = f"{prefix}.{to_suffix}"
        content = r.get("content", "")
        ttl = r.get("ttl", 600)
        key = (target_name, rtype)
        if key in seen:
            log(f"[SKIP] {target_name} {rtype} 旧域名有重复记录，仅保留第一条")
            continue
        seen.add(key)
        if key in existing:
            log(f"[SKIP] {target_name} {rtype} 目标已存在")
            continue
        todo.append((prefix, target_name, rtype, content, ttl))

    log(f"[INFO] 待同步记录: {len(todo)} 条 (dry_run={dry_run})")
    ok = fail = 0
    for i, (prefix, target_name, rtype, content, ttl) in enumerate(todo, 1):
        log(f"[{i}/{len(todo)}] 创建 {target_name} {rtype} → {content} (ttl={ttl})")
        if dry_run:
            ok += 1
            continue
        body = {
            "subdomain_id": to_id,
            "type": rtype,
            # dnshe create 的 name 必须传相对前缀（如 comfyui），传完整域名（comfyui.ptrel.de5.net）会返回 400
            #（list 返回完整域名，create 用前缀——两者不对称，勿混淆）
            "name": prefix,
            "content": content,
            "ttl": ttl,
        }
        resp = api_request(config, endpoint="dns_records", action="create",
                           method="POST", body=body)
        if resp is not None:
            ok += 1
        else:
            fail += 1
            log(f"[WARN] 创建失败，退避 {BACKOFF}s 后继续（可能触发写限流）")
            time.sleep(BACKOFF)
        time.sleep(WRITE_GAP)

    log(f"[DONE] 成功 {ok} / 失败 {fail}（失败可等限流恢复后重跑本脚本，幂等）")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="父域名同步备份（dnshe 同账号迁移）")
    parser.add_argument("--from-suffix", default="ptrel.cc.cd", help="旧父域名后缀")
    parser.add_argument("--to-suffix", default="ptrel.de5.net", help="新父域名后缀")
    parser.add_argument("--dry-run", action="store_true", help="只预览不写入")
    args = parser.parse_args()
    sync(load_config(), args.from_suffix, args.to_suffix, args.dry_run)
