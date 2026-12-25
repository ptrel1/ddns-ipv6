# 证书知识与操作指南（v2.3）

> 本文是 ddns-ipv6「🔒 证书」监控页配套的运维知识库：讲清楚 HTTPS 证书的基本原理、
> 本体系的自动续期架构、常用操作 SOP 与高频故障排查。所有命令均在本环境实测过。

## 一、基础知识五分钟

| 概念 | 一句话解释 | 在本体系中的体现 |
|------|-----------|-----------------|
| **TLS 证书** | 绑定"域名 ↔ 公钥 ↔ 有效期"的 CA 签名文件，证明"这个域名确实是这台服务器" | Let's Encrypt 签发，**有效期 90 天** |
| **到期时间 notAfter** | 浏览器拒访的硬期限，一天都不宽裕 | 监控页的"剩余天数"列就来自它 |
| **SAN** | 证书覆盖的域名清单。一张证书可绑定多个域名，也可只有一张单域名证书 | 本体系两种都有：`maiapi_multi` 是多 SAN，dsh2/ddns1 等是单域 |
| **SNI** | 握手时报出你想访问的域名，服务器据此**挑选对应证书**下发 | ⚠️ SNI 报错名字 → 下发错证书 → 浏览器报"不是私密连接" |
| **DNS-01 验证** | acme.sh 往 DNS 加一条 `_acme-challenge` TXT 记录证明域名所有权，全程不需要 80/443 端口 | 本体系统一走 dnshe TXT 验证 |

### 为什么每张证书都要"自动续期"

Let's Encrypt 有效期仅 90 天是行业刻意为之（降低泄露风险）。人工续期一个月忘一次迟早翻车，
所以本体系强制要求**全自动闭环**：定时检查 → 剩余 <30 天触发续签 → 回写 nginx → reload。
监控页就是这条自动化流水线的"质检仪表盘"——正常时应长期全绿。

## 二、本体系自动续期架构

```
┌─────────────────────────── 中转机 47.98.244.173 ────────────────────────────┐
│                                                                             │
│  cron (每天 3/9/15/21 点40分)                                               │
│    └─> acme.sh --cron                                                       │
│          │ 对每张证书判断剩余天数，<30 天则续签                              │
│          ▼                                                                  │
│  dnshe API ──临时加 _acme-challenge.<域名> TXT──► 验证通过签出新证书         │
│          │ 删除临时 TXT                                                     │
│          ▼                                                                  │
│  install-cert 部署钩子（每张证书登记过的 Le_RealFullChainPath）             │
│          ├─ 拷贝 fullchain/key 到 /etc/nginx/ssl/<站点>_*.crt/.key           │
│          └─ systemctl reload nginx（新证书即刻生效，连接不断）              │
│                                                                             │
│  nginx 443 ──按 SNI 分发──► dsh / dsh2 / ddns / ddns1 / postsup ... 各服务   │
└─────────────────────────────────────────────────────────────────────────────┘
        ▲
        │ 监控侧（ddns-ipv6 v2.3，独立于上面整条链路）
        └─ 定时 TLS 握手读 notAfter → [CERT] 告警日志 → WebUI 证书页红绿灯
```

**关键设计点**：签发（acme.sh）、部署（install-cert 钩子）、监控（ddns 探测）三层各司其职、互不依赖。
监控层用对外握手视角取证书，哪怕前三层任何一环断了，面板立刻黄灯报警——这是"防御性架构"：
**不信任上游一定工作正确，用独立通道验证最终效果**。

## 三、现役证书速查命令

在中转机上执行：

```bash
# 查看某站点的下次自动续期时间与部署路径
grep -E 'Le_NextRenewTimeStr|Le_RealFullChainPath' \
  /root/.acme.sh/<域名>_ecc/<域名>.conf

# 手动触发某张证书立即续期（一般不用，自动化会做）
/root/.acme.sh/acme.sh --renew -d <域名> --force --ecc

# 验证站点实际下发的证书（SNI 视角）
echo | openssl s_client -connect 127.0.0.1:443 -servername <域名> 2>/dev/null \
  | openssl x509 -noout -subject -enddate
```

在本机（客户端机）用外部视角严格验收：

```bash
# 不跳过证书校验的完整链路测试（--resolve 可绕过本地 DNS 缓存）
curl -sL -m 12 --resolve <域名>:443:47.98.244.173 \
  -o /dev/null -w '%{http_code} SSL:%{ssl_verify_result}\n' https://<域名>/
# SSL:0 = 证书链验证通过；HTTP 200/30x = 服务正常
```

## 四、新增域名标准 SOP（四步）

以给 `xxx.ptrel.cc.cd` 上 HTTPS 为例，四步约 5 分钟：

```bash
# ① dnshe 创建静态 A 记录（凭证在 ddns-ipv6 config/env.toml 的 [api] 段）
curl -X POST "https://api005.dnshe.com/index.php?m=domain_hub&endpoint=dns_records&action=create" \
  -H "X-API-Key: $KEY" -H "X-API-Secret: $SEC" -H "Content-Type: application/json" \
  -d '{"subdomain_id":404037,"name":"xxx","type":"A","content":"47.98.244.173","ttl":600}'
#    ⚠️ 指向中转机固定 IP 的记录勿加入 DDNS 监控（会被动态 IP 覆盖）

# ② 中转机签发并安装（一步到位，含自动续期+自动回写钩子）
/root/.acme.sh/acme.sh --issue --dns dnshe -d xxx.ptrel.cc.cd --keylength ec-256 --server letsencrypt
/root/.acme.sh/acme.sh --install-cert -d xxx.ptrel.cc.cd --ecc \
  --key-file /etc/nginx/ssl/xxx_ptrel_cc_cd.key \
  --fullchain-file /etc/nginx/ssl/xxx_ptrel_cc_cd_fullchain.crt \
  --reloadcmd "systemctl reload nginx"
#    ⚠️ install-cert 必须执行！漏掉的话续期后不会回写 nginx（见排查 §六-2）

# ③ 克隆现有 server 块改三个地方：server_name、两张证书路径、proxy_pass 目标端口
sed 's/server_name 老域名;/server_name xxx.ptrel.cc.cd;/; s|老前缀_ptrel_cc_cd|xxx_ptrel_cc_cd|g' \
  /etc/nginx/conf.d/老域名.conf > /etc/nginx/conf.d/xxx.ptrel.cc.cd.conf
nginx -t && systemctl reload nginx

# ④ 纳入证书监控：本机 ddns-ipv6 config/env.toml 的 [certs] 加 [[certs.targets]] 后重启
```

## 五、与 ddns 证书监控面板联动

- 监控配置在 `config/env.toml [certs].targets`，纯标准库 TLS 握手实现，零 SSH/acme 依赖；
- 告警双通道：daemon 日志关键词 `[CERT]`（Postlook 可远程检索）+ WebUI 操作日志（action=`cert-warn/cert-expired/cert-error`）；
- 同目标**每天最多告警一次**防刷屏；「立即检查」按钮强制即时告警一次；
- 正常态判定：`ok` ≥ 15 天绿色 / `warn` ≤14 天黄色呼吸灯 / `expired` 红 / `error` 灰（网络不通也会报错，先查链路再查证书）。

## 六、故障排查手册（按出现频率排序）

### 1. 浏览器报「您的连接不是私密连接」
按下表逐层定位：

| 现象 | 根因 | 处理 |
|------|------|------|
| 证书显示的是**别的域名** | 该站点没有自己的 server 块/SNI 未命中，落到了兜底站点 | 补建 nginx conf 并 reload（典型案例：ddns WebUI 曾长期如此） |
| 证书域名对但**已过期** | 自动续期断链 | 见第 2 条排查 |
| 域名解析到旧 IP | 公共 DNS 缓存未过期（TTL 最长 10 分钟，运营商递归可能拖数小时） | 换 DNS（223.5.5.5）或等缓存过期；重要服务上双域名保险 |

### 2. 续期成功了但站点还是旧证书
**根因**：该证书当年只 `--issue` 没有 `--install-cert`，缺部署钩子。
**确认**：`grep Le_RealFullChainPath /root/.acme.sh/<域名>_ecc/*.conf` 输出为空即中招。
**修复**：按 §四② 补装一遍即可（历史案例：resume/git.ptrel.asia/ant.ptrel.asia 于 2026-08-27 补装）。

### 3. 续期失败：dnshe 返回 429「请求被拒绝」
dnshe 对**写操作有账号级速率限制**且恢复慢（可达数十分钟），短时间批量签证书/反复创建 TXT 会触发。
预防：避免集中签发（间隔拉开）；若已经限流，等待后再试，不要连续重试加剧限制。
另注意清理残留的 `_acme-challenge.*` TXT 记录（list 接口 GET 方式查询）。

### 4. 监控面板某目标「不可达」但证书没过期
这不是证书问题！error 状态 = TCP/TLS 握手不通。排查顺序：
frp 隧道是否存活（本机 `supervisorctl status frpc frpc22`）→ 中转机 nginx 是否运行 → 目标端口安全组。修好链路面板自愈。

---
*维护记录：2026-08-27 由 ddns-ipv6 v2.3 建立，与 `/main/skill/ddns-ipv6.md` 全局档案同步维护。*
