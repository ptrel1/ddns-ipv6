# DDNS IPv6 项目 Skill

> 本项目同时有全局 skill：`/main/skill/ddns-ipv6.md`（服务器运维视角，含当前域名清单、SSL 证书、已知问题）。本项目文件侧重开发与配置细节。
> 🔒 **敏感凭据（阿里云 AccessKey、密码）见本地 `skill/secret.md`**（该文件已 gitignore，不提交）。本文档及任何被 git 跟踪的文件**严禁**出现凭据明文。

## 项目概述
DDNS IPv6 动态域名解析服务，通过 dnshe.com API 自动更新 AAAA 记录。
v2.0 新增 FastAPI WebUI 管理界面，支持多域名管理、用户认证、操作日志。
v2.1 新增双循环检测架构（10s 快速检测 + 300s 全量同步）、HTTPS 端口可配置、DNS 记录在线编辑、API 调用统计可视化。
v2.2 新增**阿里云云解析 provider**：原有 dnshe 功能完全不动，通过 `[[domains]].provider` 字段选择 `dnshe` 或 `aliyun` 后端，两套 CRUD 并存。
v2.3（2026-08-27）新增**证书到期监控**：`app/certs.py` 纯标准库 TLS 握手探测（内置最小 DER 解码提取 notAfter，不依赖 acme/openssl/SSH），配置 `[certs].targets`，守护循环独立周期检查；临期/过期/不可达写 `[CERT]` 告警日志（同目标每天至多一条），WebUI 新增「🔒 证书」页与 `GET /api/certs`、`POST /api/certs/check`。
v2.4（2026-09-07）新增**父域名同步备份（双写）**：`app/core.py` 新增 `expand_domains()` 展开层，`config/env.toml` 新增 `[[parent_domains]]`（`suffix`+`subdomain_id`+`enabled`）。同一组子域名前缀（`[[domains]]`）对每个启用的父域名各建/更新一条记录，实现「多父域名并行同步 + 备份」。daemon 主循环/热加载改走 `expand_domains()`（展开 id 变为 `id@后缀` 区分）；WebUI 域名页新增「🔁 父域名同步备份」说明卡（场景+知识）；新增 `sync_parent_domains.py`（只读 list diff + 受控节奏写入，幂等重跑，--dry-run 预览）用于首次迁移静态记录。⚠️ 关键坑：**dnshe create 的 `name` 必须传相对前缀**（list 返回完整域名，勿混）。

## 关键路径
- 项目根目录: `/main/app/github/ddns-ipv6`
- 配置文件: `config/env.toml`（已 gitignore）
- 配置模板: `config/template/env.template.toml`
- SQLite 数据库: `data/ddns.db`（已 gitignore）
- 日志目录: `/main/log/app/`
- API 文档: `doc/api/README.md`
- 证书文档: `doc/ssl/README.md`（acme.sh 申请 *.ptrel.cc.cd 通配符证书）
- 阿里云接入文档: `doc/aliyun.md`（v2.2 阿里云 provider 完整接入步骤）
- 外部设备排查指引: `doc/troubleshooting.md`（IPv6 连不上/解析不生效排查流程）

## 阿里云云解析支持（v2.2 进行中）

> 目标：ddns-ipv6 同时支持 **dnshe** 与 **阿里云云解析** 两个 provider，原有 dnshe 功能不动，通过配置切换。

### 架构
```
config/env.toml
  [aliyun]            ← 新增段：access_key_id / access_key_secret
  [[domains]]
    provider = "dnshe"  ← 默认（原有）
    provider = "aliyun" ← 新增，走阿里云 OpenAPI
```

### 代码结构
| 文件 | 说明 |
|------|------|
| `app/aliyun_dns.py`（新增） | 阿里云 OpenAPI 封装：HMAC-SHA1 签名、`DescribeDomainRecords`/`AddDomainRecord`/`UpdateDomainRecord`/`DeleteDomainRecord` |
| `app/core.py` | `check_and_update_domain` 按 `provider` 分发：`_check_and_update_domain_dnshe`（原逻辑）/ `_check_and_update_domain_aliyun`（新增） |
| `config/env.toml` | `[aliyun]` 段 + 各域名 `provider` 字段 |
| WebUI | 域名列表按 provider 显示徽章（dnshe 灰 / 阿里云 橙），dns-records 接口合并两provider记录并打标签；创建子域名/添加记录模态框带 provider 下拉（dnshe 注册子域名 / 阿里云直接建 AAAA 记录） |
| `GET /api/help` | 无需登录返回使用说明+接口文档+AI 决策规则（供外部工具/AI 发现服务能力） |

### 阿里云凭据（RAM 子账号 power-user-access）
- 🔒 **AccessKey 明文见本地 `skill/secret.md`**（已 gitignore）与 `config/env.toml` 的 `[aliyun]` 段
- 已授权：云解析 DNS 记录管理（DescribeDomainRecords/AddDomainRecord/UpdateDomainRecord/DeleteDomainRecord）
- ⚠️ **严禁**把 AccessKey 写入 skill/README/doc 等被 git 跟踪的文件，否则 GitHub push protection 拦截；泄露需到阿里云 RAM 轮换密钥
- 若本地 config/env.toml 缺失该段，从 `skill/secret.md` 补写

### 阿里云托管域名（2026-08-15 实测）
| 域名 | 已有记录 | 说明 |
|------|---------|------|
| `ptrel.asia` | `ipv6.AAAA → 240e:390:3c7:ef00::8a8`、`@.A → 47.98.244.173`、`ant.A → 47.98.244.173`、`newapi.A / newapi2.A → 47.98.244.173` | 云解析中唯一域名，NS 托管在阿里云 |

**ant.ptrel.asia（Antigravity 2 API，2026-08-15 配置）**
- A 记录 → `47.98.244.173`（阿里云固定 IP，**手动维护，勿加 DDNS**——DDNS 会覆盖成本机 NAT IP）
- 证书：Let's Encrypt ECC，`/etc/nginx/ssl/ant_ptrel_asia_fullchain.crt`（acme.sh DNS 验证，2026-10-13 自动续期，到 2026-11-13）
- nginx：`/etc/nginx/conf.d/ant-ptrel-asia.conf`，443 反代 → `127.0.0.1:58045`（frp 隧道 → 本机 8045）
- 访问：`https://ant.ptrel.asia`（HTTP 自动 301 跳 HTTPS）
- frp：`ant2api8045` 隧道（本地 8045 → 公网 58045）

**newapi.ptrel.asia（New API #1，2026-08-15 配置）**
- A 记录 → 47.98.244.173（手动，勿加 DDNS）；证书 `/etc/nginx/ssl/newapi_ptrel_asia_fullchain.crt`
- nginx `newapi-ptrel-asia.conf`：443 → `127.0.0.1:53100`（frp `newapi3100`：本地 3100 → 公网 53100）
- 访问 `https://newapi.ptrel.asia`

**newapi2.ptrel.asia（New API #2，2026-08-15 配置）**
- A 记录 → 47.98.244.173（手动，勿加 DDNS）；证书 `/etc/nginx/ssl/newapi2_ptrel_asia_fullchain.crt`
- nginx `newapi2-ptrel-asia.conf`：443 → `127.0.0.1:53102`（frp `newapi3102`：本地 3102 → 公网 53102）
- 访问 `https://newapi2.ptrel.asia`

**git.ptrel.asia（Gitea，2026-08-15 配置）**
- A 记录 → 47.98.244.173（手动，勿加 DDNS）；证书 `/etc/nginx/ssl/git_ptrel_asia_fullchain.crt`
- nginx `git-ptrel-asia.conf`：443 → `https://127.0.0.1:53103`（**注意反代用 https，gitea 自身 PROTOCOL=https**）+ `proxy_ssl_verify off`
- gitea 配置 `/main/app/gitea/config/app.ini`：DOMAIN/ROOT_URL/SSH_DOMAIN 已改为 `git.ptrel.asia`
- frp：`gitea3103`（本地 3103 → 公网 53103）、`giteaSSH2222`（本地 2222 → 公网 52222）
- 访问：`https://git.ptrel.asia`（Web）、SSH 克隆 `git@git.ptrel.asia:52222:a1/repo.git`（或 :2222 内网）

**maiapi1/maiapi2.ptrel.cc.cd（New API 双实例走 cc.cd，2026-08-15 配置）**
- 走阿里云 HTTPS（不受 ptrel.asia 备案影响）：A 记录已在 dnshe（47.98.244.173）
- 证书：cc.cd 通配符 `/main/app/github/frp/ssl/ptrel_fullchain.crt`（阿里云）
- nginx：`maiapi1-cc-cd.conf` / `maiapi2-cc-cd.conf`：443 → `127.0.0.1:53100/53102`（复用 newapi3100/3102 frp TCP 隧道）
- ⚠️ 废弃 frp 的 `maiapi2` https 隧道（frps 无 vhostHTTPSPort，必然失败）
- 访问：`https://maiapi1.ptrel.cc.cd`、`https://maiapi2.ptrel.cc.cd`（IPv4 走阿里云；IPv6 好的设备走 AAAA 直连本机，双栈共存）
- ✅ **公告已改为 cc.cd 地址**（2026-08-15）：new-api → `https://maiapi1.ptrel.cc.cd/v1/`、new-api2 → `https://maiapi2.ptrel.cc.cd/v1/`（数据库 options 表 Notice/ServerAddress/passkey.rp_id，因 newapi.ptrel.asia 未备案被拦）
- ⚠️ **maiapi1 AAAA 记录已删**（2026-08-15）：用户 Mac 访问 maiapi1 ERR_CONNECTION_CLOSED（IPv6 直连路径问题），删 AAAA 强制走阿里云 IPv4（47.98.244.173）。ddns 配置 `maiapi1-aaaa` 已移除（防重新创建）。maiapi2 保留双栈（Mac 可访问）
- 已删除 ddns WebUI 里 maiapi1/maiapi2 的 AAAA+A 双栈中错误指向：A→47.98.244.173 保留（走阿里云）

**postsup.ptrel.asia（PostSup，2026-08-15 部署）**- PostSup = supervisor 管理平台（Go 单二进制，项目 `/main/app/github/postsup`）
- A 记录 → 47.98.244.173（手动，勿加 DDNS）；证书 `/etc/nginx/ssl/postsup_ptrel_asia_fullchain.crt`
- nginx `postsup-ptrel-asia.conf`：443 → `127.0.0.1:55014`（frp `postsup5014`：本地 5014 → 公网 55014）
- supervisor：`/main/server/supervisor/conf.d/postsup.conf`，程序 `postsup`
- ⚠️ 端口从默认 5013 改 **5014**（5013 被 supervisor-webui 占用）；supervisor_dir 改本机 `/main/server/supervisor/conf.d/`
- 账号：admin / 🔒（密码见 `skill/secret.md`，配置在 `config/ops.toml` `[account.users]`）
- 访问：`https://postsup.ptrel.asia`；构建：`go build -o bin/psupd ./cmd/psupd`（需代理拉依赖）
- 登录 API：`POST /api/login`（`{"username","password"}` → `{"ok":true}`）
- ⚠️ gitea 是 HTTPS 服务，nginx 反代必须 `proxy_pass https://` + `proxy_ssl_verify off`；若用 http 反代会 400

> 注意：`ptrel.cc.cd` 的 NS 在 dnshe（免费域名，无法迁到阿里云），阿里云只能管理 `ptrel.asia` 等托管在阿里云云解析的域名。

### 接入步骤（供后续实施）
1. 确保 `config/env.toml` 有 `[aliyun]` 段（AccessKey 已写入）
2. 在 `[[domains]]` 添加阿里云域名，如：
   ```toml
   [[domains]]
   id = "asia-ipv6"
   provider = "aliyun"
   subdomain_id = 0            # 阿里云不用 subdomain_id，占位即可
   record_name = "ipv6.ptrel.asia"
   record_type = "AAAA"
   ttl = 600
   enabled = true
   ```
3. 重启：`supervisorctl restart ddns-ipv6`
4. 验证：`dig @ns1.alidns.com ipv6.ptrel.asia AAAA`
5. 全量同步时按 provider 分发，阿里云走 `app/aliyun_dns.py`

### 阿里云 API 已知坑
- 记录名拆分：`ipv6.ptrel.asia` → RR=`ipv6`，主域=`ptrel.asia`；主域记录 RR=`@`
- `UpdateDomainRecord` 阿里云可用（与 dnshe 不同，无需先删后建）
- 签名算法：HMAC-SHA1，密钥 = Secret + "&"，规范化查询串按字典序 URL 编码

## Supervisor 进程
守护进程和 WebUI 合并为同一个进程（WebUI 在子线程中运行）：
- `ddns-ipv6`: 后台检测守护进程 + WebUI 管理界面（`ddns_daemon.py`，端口 5080）
- 旧 `ddns-ipv6-webui` 独立进程已废弃，勿再部署

### 配置文件
- 项目内模板: [`ddns-ipv6.conf`](ddns-ipv6.conf)（单个 program）
- 部署目标: `/main/server/supervisor/conf.d/ddns-ipv6.conf`
  （`/etc/supervisord.conf` 的 `[include]` 加载 `/main/server/supervisor/conf.d/*.conf`）

### 部署流程
```bash
# 1. 复制配置文件到 supervisor 目录
sudo cp ddns-ipv6.conf /main/server/supervisor/conf.d/

# 2. 更新 supervisor 并启动
sudo supervisorctl update

# 3. 查看状态
sudo supervisorctl status ddns-ipv6
```

### 常用命令
```bash
# 查看状态
supervisorctl status ddns-ipv6

# 重启
supervisorctl restart ddns-ipv6

# 查看日志
tail -f /main/log/app/ddns-ipv6.log

# 修改配置后重载
supervisorctl update
```

### 一键部署脚本
```bash
sudo bash deploy.sh
```

### 注意事项
- 修改 supervisor 配置后必须执行 `supervisorctl update` 才能生效
- 日志文件限制 1MB，自动轮转（保留 0 个备份）
- WebUI 在守护进程的子线程中运行，进程退出时自动关闭
- 如果 supervisor 未安装，先安装：`apt install supervisor`

## 依赖
- 守护进程: Python 3.11+ 标准库
- WebUI: fastapi, uvicorn, jinja2, python-multipart, itsdangerous

## 注意事项
- 配置文件格式为 TOML，多域名使用 `[[domains]]` 数组
- WebUI 登录账号：admin / 🔒 见本地 `skill/secret.md`（2026-08-27 已弃用默认密码 admin123 并轮换为强密码）
- 修改 supervisor 配置后需 `supervisorctl update`
- 旧版 `ddns.py` 保留兼容，新版守护进程为 `ddns_daemon.py`

## 公网服务部署方法（完整流程，2026-08-15 实操验证）

> 把本机服务暴露到公网并配域名访问的**标准流程**。适用两类域名：
> - **ptrel.cc.cd**（dnshe 托管，动态 IP → DDNS 自动更新）
> - **ptrel.asia**（阿里云云解析，固定 IP → 手动 A 记录）

### 流程总览

```
┌──────────────────────────────────────────────────────────┐
│ 步骤1 服务本机运行（supervisor / docker）                │
│ 步骤2 内网可达（本机 127.0.0.1:PORT）                    │
│ 步骤3 公网可达（frp 隧道 或 直接公网 IP）                │
│ 步骤4 DNS 记录（A/AAAA 指向公网入口）                    │
│ 步骤5 SSL 证书（*.ptrel.cc.cd 通配 / 单域名）            │
│ 步骤6 阿里云 nginx 443 反代 → 公网端口                   │
│ 步骤7 验证 https://域名                                │
└──────────────────────────────────────────────────────────┘
```

### 步骤详解

**① 本机服务**
- supervisor 部署：`/main/server/supervisor/conf.d/*.conf` + `supervisorctl update`
- 确认监听：`ss -tlnp | grep PORT`

**② frp 隧道（内网→公网）**
- 修改 `/main/app/github/frp/frpc_a5.toml`：
```toml
[[proxies]]
name = "mysvc-PORT"
type = "tcp"
localIP = "127.0.0.1"
localPort = PORT
remotePort = 58xxx          # 公网端口（5 位数）
```
- 重启：`supervisorctl restart frpc`（**严禁重启 frpc22 / kill**）
- 验证：阿里云上 `timeout 5 bash -c 'echo > /dev/tcp/127.0.0.1/58xxx'`

**③ 判断域名归属 → 加 DNS 记录**

| 域名 | provider | 记录方式 | IP |
|------|----------|---------|-----|
| `*.ptrel.cc.cd` | dnshe | **DDNS 自动**（env.toml 加 [[domains]] + restart） | 本机动态 IP |
| `*.ptrel.asia` | aliyun | **手动 A 记录**（勿加 DDNS！） | 阿里云固定 IP `47.98.244.173` |

- dnshe：`config/env.toml` 加 `[[domains]]` → `supervisorctl restart ddns-ipv6`
- 阿里云：WebUI「创建子域名」选阿里云 或 直接调 `app/aliyun_dns.py`
- ⚠️ **阿里云域名的 A 记录指向 47.98.244.173（frps 服务器），绝不能被 DDNS 覆盖成本机 NAT IP**

**④ SSL 证书**

| 情况 | 方法 |
|------|------|
| `*.ptrel.cc.cd` | 已有通配符 `/etc/nginx/ssl/ptrel_fullchain.crt`（acme.sh 自动续期） |
| 新 `.asia` 域名 | 阿里云服务器：`~/.acme.sh/acme.sh --issue --dns dns_ali -d 域名`（用阿里云 AccessKey DNS 验证）→ 拷贝到 `/etc/nginx/ssl/` |

**⑤ 阿里云 nginx 反代**（`/etc/nginx/conf.d/xxx.conf`）
```nginx
server {
    listen 443 ssl http2;
    server_name 域名;
    ssl_certificate /etc/nginx/ssl/证书.crt;
    ssl_certificate_key /etc/nginx/ssl/证书.key;
    location / {
        proxy_pass http://127.0.0.1:58xxx;   # frp 公网端口
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
server { listen 80; server_name 域名; return 301 https://$server_name$request_uri; }
```
- `nginx -t && nginx -s reload`

**⑥ 验证**
```bash
dig @114.114.114.114 域名 A
curl -sk -o /dev/null -w "%{http_code}\n" https://域名/
```

### 已应用实例
- **ant.ptrel.asia**（Antigravity 2 API）：A 记录 47.98.244.173 + acme 证书 + nginx 443→58045→frp→本机8045
- **ddns.ptrel.cc.cd**：DDNS AAAA + 通配符证书 + nginx 443→5080
- **dsh.ptrel.cc.cd**：A 记录 47.98.244.173 + nginx 443→53080→frp→本机3080
- **resume.ptrel.cc.cd**（ResumeCraft，2026-08-23 接入）：frp `resumecraft5015`(5015→55016)，DNS 已配（resume-aaaa+resume-a），目标 A→47.98.244.173 走 cc.cd 稳定链路（需 acme 单独签发 resume 证书）

> ⚠️ **`*.ptrel.asia`（阿里云托管、需备案）已弃用**：ResumeCraft 等新服务统一走 `*.ptrel.cc.cd`（dnshe 免备案）体系。完整 ResumeCraft 域名实施见其 `skill/skill.md`「公网域名访问配置」。

### ⚠️ ant2api 区域限制修复记录（2026-08-15）
- **现象**：ant2api 调用返回 `400 User location is not supported for the API use`（FAILED_PRECONDITION）
- **根因**：ant2api 上游 `daily-cloudcode-pa.sandbox.googleapis.com`（Cloud Code 内部 API）按**出口 IP 地区**判定，而 mihomo 默认节点（日本高级 IEPL 专线 2 等）出口被 Google 标记为不支持区域
- **排查过程**：本地直连/公网端口/域名 HTTPS 全链路都通（403/401 是上游拒绝），逐个节点测试才定位到节点 IP 问题
- **修复**：mihomo 新增 `ant2api-SG` 分组（`filter: 新加坡高级 IEPL 专线 3`）+ rules 加 `DOMAIN-SUFFIX,googleapis.com,ant2api-SG` → Cloud Code API 走新加坡节点
- **可用节点实测**：`🇸🇬 新加坡高级 IEPL 专线 3`（3/3 稳定）✅；`🇯🇵 日本实验性 IEPL 专线 1`（2/3 不稳定）
- **教训**：Google 系 API 的区域限制是**节点 IP 级**，不是账号级；换节点即可解决，无需动 ant2api/账号

### 常见坑
- frp 隧道端口必须 5 位数（如 58045），避免与公网常见端口冲突
- 阿里云 nginx 反代目标 = **frp 公网端口**（127.0.0.1:58xxx），不是本机原始端口
- HTTPS 服务如遇 WebSocket/SSE 需 `proxy_buffering off` + Upgrade 头
- acme.sh 的 `--server letsencrypt` 与 ARI 续期窗口（自动，无需 cron 手动）

## 公网访问配置

### 方式一：Nginx HTTPS 反向代理（推荐）

已有通配符 SSL 证书 `/etc/nginx/ssl/ptrel_fullchain.crt`，域名 `*.ptrel.cc.cd`。

```nginx
# /etc/nginx/conf.d/ddns-webui.conf
server {
    listen 443 ssl http2;
    listen [::]:443 ssl http2;
    server_name ddns.ptrel.cc.cd;

    ssl_certificate /etc/nginx/ssl/ptrel_fullchain.crt;
    ssl_certificate_key /etc/nginx/ssl/ptrel.key;

    location / {
        proxy_pass http://127.0.0.1:5080;
        proxy_http_version 1.1;
        proxy_set_header Upgrade $http_upgrade;
        proxy_set_header Connection "upgrade";
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}

server {
    listen 80;
    listen [::]:80;
    server_name ddns.ptrel.cc.cd;
    return 301 https://$server_name$request_uri;
}
```

重载 nginx：
```bash
sudo nginx -s reload
```

### 方式二：直接端口访问
WebUI 默认监听 `0.0.0.0:5080`，防火墙放行即可：
```bash
# 如果使用 firewalld
firewall-cmd --add-port=5080/tcp --permanent
firewall-cmd --reload
```

### 方式三：frp 内网穿透
如果服务器在内网，通过 frp 暴露：
```ini
# frpc.ini
[ddns-webui]
type = tcp
local_ip = 127.0.0.1
local_port = 5080
remote_port = 5080
```

### DNS 记录
在 dnshe.com 面板添加 AAAA 记录指向服务器 IPv6 地址：
```
名称: ddns
类型: AAAA
值: 240e:390:364:1771::137
TTL: 600
```

或通过 WebUI API 直接创建：
```bash
# 先登录
curl -c /tmp/cookies.txt -X POST http://localhost:5080/login \
  -H "注: DDNS_PASSWORD 见本地 skill/secret.md(勿写明文)" \
  -d "username=admin&password=$DDNS_PASSWORD"

# 创建子域名
curl -b /tmp/cookies.txt -X POST http://localhost:5080/api/domains/register-subdomain \
  -H "Content-Type: application/json" \
  -d '{"subdomain": "ddns", "rootdomain": "ptrel.cc.cd"}'

# 添加 DDNS 监控
curl -b /tmp/cookies.txt -X POST http://localhost:5080/api/domains \
  -H "Content-Type: application/json" \
  -d '{
    "id": "ddns",
    "record_name": "ddns.ptrel.cc.cd",
    "subdomain_id": 404037,
    "record_type": "AAAA",
    "ttl": 600,
    "enabled": true
  }'
```

## 日志查看

### 方式一：WebUI 页面
访问 `/logs` 页面，切换到 **⚙️ 守护进程日志** Tab：
- 支持选择行数（50/100/200/500）
- 支持关键词筛选（如输入 `error` 只看错误日志）
- 支持手动刷新

### 方式二：API 接口
```bash
# 先登录
curl -c /tmp/cookies.txt -X POST http://localhost:5080/login \
  -H "注: DDNS_PASSWORD 见本地 skill/secret.md(勿写明文)" \
  -d "username=admin&password=$DDNS_PASSWORD"

# 读取最新 100 行
curl -b /tmp/cookies.txt "http://localhost:5080/api/logs/daemon?lines=100&tail=true"

# 按关键词筛选（如 error）
curl -b /tmp/cookies.txt "http://localhost:5080/api/logs/daemon?lines=200&tail=true&keyword=error"

# 读取开头 50 行
curl -b /tmp/cookies.txt "http://localhost:5080/api/logs/daemon?lines=50"
```

### 方式三：服务器直接查看
```bash
# 实时跟踪最新日志
tail -f /main/log/app/ddns-ipv6.log

# 查看最近 100 行
tail -100 /main/log/app/ddns-ipv6.log

# 只看错误
grep "ERROR" /main/log/app/ddns-ipv6.log

# 按时间范围查看（如 5 月 24 日）
grep "2026-05-24" /main/log/app/ddns-ipv6.log
```

### 日志文件说明
| 文件 | 说明 |
|------|------|
| `/main/log/app/ddns-ipv6.log` | 守护进程日志（含 WebUI 启动信息） |
| `data/ddns.db` 的 `ddns_logs` 表 | WebUI 操作日志（通过 API 查询） |

## API 文档
详见 [`doc/api/README.md`](doc/api/README.md)

## 速率限制
- dnshe API 限制：**60 次/分钟**（文档标注）
- 软件预警阈值：**300 次/小时**（`app/models.py` 中 `API_HOURLY_LIMIT`）
- 超出预警时：跳过本次调用，等待下一轮（不缓存，避免积压）
- 每次 API 调用自动记录到 `api_call_log` 表
- 仪表盘展示折线图 + 实时速率状态

## v2.1 双循环检测架构
- **快速检测循环**：10s 间隔，`ip -6 addr show` 获取本机 IPv6，与上次对比，变化则立即更新
- **全量同步循环**：300s 间隔，遍历所有 enabled 域名，dnshe API 查询/创建/更新（先删后建），自动清理 name 重复拼接的脏数据
- 双循环协同：快速检测保响应速度，全量同步保最终一致性

## ⚠️ dnshe API 403（2026-12-25）：Python-urllib UA 被 WAF 拦

- 现象：守护日志刷 `[ERROR] API HTTP 错误 403: Forbidden`，全量检测 28 域名全 error（「查询 DNS 记录失败」）。
- 根因：dnshe 前置 WAF 把 `User-Agent: Python-urllib/3.x` 判为机器人 → `403 error code: 1010`；同参数换 `curl` UA → 200。
- 修复：`app/core.py:api_request()` 的 headers 加 `"User-Agent": "curl/8.5.0"`。
- 验证：`api_request(config,"dns_records","list",{"subdomain_id":404037})` 返回 success；重启 daemon 后 403 消失（仍有偶发 `API 请求异常: read timed out` / `handshake operation timed out`，可重试）。
- 另：`create_record` / `update_record` 的日志文案原写死 "AAAA"，已改为按 `record_type` 输出（A 记录也显示 AAAA 会误导）。

## 已知问题（2026-08-15 已修复）
- ~~守护进程日志持续出现 `API HTTP 错误 400: Bad Request` + `创建 AAAA 记录失败`~~
- ✅ **已定位并修复**：根因是 `napcat_na` / `napcat_Hilda` / `napcat_hilda` 三个域名带下划线，dnshe 的 A/AAAA 记录名不允许下划线 → 每轮创建必 400。已重命名为 `napcat-na` / `napcat-Hilda` / `napcat-hilda`（连字符），创建成功。
- 恢复：重启 ddns-ipv6 后 400 不再出现；首次重启触发 dnshe 60次/分钟限流(429)属瞬时现象，下一轮全量同步自动恢复。

## 2026-08-15 双栈改造记录
- 给所有 AAAA 域名补了对应 A 记录（IPv4 DDNS），实现 A+AAAA 双栈
  - env.toml 每域名两个 `[[domains]]` 块（record_type 不同），id 用 `-a` 后缀区分（如 ddns + ddns-a）
  - 全局共 31 条域名配置（15 AAAA + 16 A，含原有 ipv4z）
- **背景**：外部设备纯 IPv6 出口不可用（test-ipv6 实测），加 A 记录让其 fallback 到 IPv4
  - ⚠️ A 记录指向公网出口 `115.197.187.231`（NAT 后），公网 80/443 不可达，内网设备可经 NAT 回流访问
  - 公网访问仍走 frp + 阿里云反代；域名无 nginx 站点时外部仍不可达
- `/domains` WebUI：`renderRecords` 重构为按域名分组，A+AAAA 合并为一行显示（`buildStackRow`），各自记录保留独立编辑/删除
- **双栈独立 DDNS 控制**（2026-08-15）：`ddnsMap` 改按 `record_name|record_type` 索引，A/AAAA 各自独立"加入DDNS/退出DDNS"（`enableDDNS(name,id,subdomain,type)` + `removeDDNS`）。场景：A 指向阿里云固定 IP 不需 DDNS，AAAA 动态更新需 DDNS。**注意**：`enableDDNS` 生成的配置 id 为 `子域名-类型小写`（如 maiapi1-aaaa）
- **全量同步优化**（防 dnshe 429 限流）：快速检测(10s)已覆盖 IP 变化，全量同步(300s)增加跳过逻辑
  - `last_sync_map`（domain_id -> (ip, status)）记录上次同步结果
  - 非强制轮次：IP 未变且上次 ok → 跳过远端 API 调用（A 记录用缓存 IPv4 判断）
  - 强制轮：`force_full_interval = 1800s` 兜底真查远端（防远端记录被外部改/删）
  - 双栈后 32 域名每轮全量必触发 dnshe 60次/分钟限流，优化后非强制轮几乎零 API 调用

## 本机直连 local_access（v2.5，2026-12-25）

**目标**：本机访问自己的域名时直接命中 `127.0.0.1` 上的本机服务，跳过 frp / 中转机 nginx。
由守护进程自动维护（幂等、可关闭）：`ddns_daemon.py` 主循环按 `[local_access].check_interval`（默认 30s）调 `app/local_access.py:apply(config)`（**enabled=false 也会调**，负责清理）。

### 配置（`config/env.toml`）

```toml
[local_access]
enabled = true
check_interval = 30
hosts_file = "/etc/hosts"
nginx_conf = "/etc/nginx/conf.d/ddns-local.conf"
nginx_reload = true
forwarded_for = "192.168.31.133"   # ⚠️ 不要用 127.0.0.1（见下）

[[local_access.services]]
domains = ["dsh.ptrel.cc.cd"]
upstream = "http://127.0.0.1:3080"
cert = "/etc/nginx/ssl/mai.crt"
key = "/etc/nginx/ssl/mai.key"
# 一组 = 一个 nginx server（同 upstream + 同一张证书的域名放一组）
```

当前本机 5 组 / 6 域名（dsh1 3080、dsh2 3081、dsh3-go 3082）。

### 它改哪两处（都是托管区块 / 生成文件）

1. `/etc/hosts` 标记区块（**其它行一字不动**）：

```
# >>> ddns-ipv6 local-hosts >>>
127.0.0.1 dsh.ptrel.cc.cd dsh.ptrel.de5.net dsh1.ptrel.de5.net dsh2.ptrel.cc.cd dsh2.ptrel.de5.net dsh3.ptrel.de5.net
# <<< ddns-ipv6 local-hosts <<<
```

2. `/etc/nginx/conf.d/ddns-local.conf`（整份自动生成，含唯一一处 `map $http_upgrade $connection_upgrade`；443 TLS 反代 + 80 → 301；`client_max_body_size 50m`、`proxy_read/send_timeout 86400s`、`proxy_buffering off`、**不带 http2**）

### hosts_only（v2.5.1）：本机 nginx 已有站点的域名只补 hosts

⚠️ 这类域名**不能再生成 server 块**（会和本机已有站点 `server_name` 冲突）。所以有第二组配置：

```toml
[[local_access.hosts_only]]
domains = ["git.ptrel.cc.cd", "ddns.ptrel.cc.cd", "maiapi1.ptrel.cc.cd", "1panel.ptrel.cc.cd", ...]
```

- 只写进 `/etc/hosts` 标记区块（→127.0.0.1），nginx 生成文件只由 `[[local_access.services]]` 决定
- 只剩 hosts_only（没有任何 services）时 apply 会删除旧的 `ddns-local.conf`（不写只有 map 的空文件）
- 当前 12 个：1panel / ant / api / ddns / git / maiapi / maiapi1 / maiapi2 / maistudy / mcphub / mcphub1 / sup（均 `.ptrel.cc.cd`）

### 内网 DNS（v2.5.2）：同 Wi-Fi 设备也走内网直连

`/etc/hosts` 只改本机 → 同 Wi-Fi 的其他设备（手机/电脑）仍按公网 DNS 解析（A→WAN IP / 中转机，AAAA→已失效旧 IPv6）→ 多半打不开。
`[local_access].lan_dns_hosts` 让守护进程额外维护一份 **dnsmasq 的 addn-hosts 文件**，把 18 个域名解析到**本机 LAN IP**（不是 127.0.0.1）：

```toml
[local_access]
lan_dns_hosts = "/etc/dnsmasq.d/ddns-lan.hosts"   # 空 = 关闭内网 DNS
lan_dns_pidfile = "/run/dnsmasq-lan.pid"          # 改完内容后给 dnsmasq 发 SIGHUP
lan_ip = ""                                       # 空 = 每轮自动探测主网卡 IPv4（DHCP 换址自动跟随）
```

- 生成内容：头注释 + 一行 `<LAN IP> <18 个域名>`；内容不变不写盘
- dnsmasq 实例由 supervisor 程序 **`dnsmasq-lan`** 跑（配置 `/etc/dnsmasq.d/ddns-lan.conf`，仓库副本 `lan-dns.dnsmasq.conf` + `lan-dns.supervisor.conf`）：
  `interface=enp3s0` + `except-interface=lo` + `bind-dynamic`（只绑 LAN 网卡，**不碰** systemd-resolved 的 127.0.0.53/54），`no-resolv` + 上游 `223.5.5.5 / 119.29.29.29 / 192.168.31.1`，`addn-hosts=/etc/dnsmasq.d/ddns-lan.hosts`，`no-hosts`（否则会读 /etc/hosts 里的 127.0.0.1）
- 设备侧：把 Wi-Fi 的 **DNS 手动设为 `<本机 LAN IP>`**（如 192.168.31.133）；其它域名照常转发上游
- 端口不变：7 个站点仍是 **4443**（`https://1panel.ptrel.cc.cd:4443`），其余 443
- ⚠️ dnsmasq 发 SIGHUP 才重读 addn-hosts；`lan_ip` 自动探测见 `detect_lan_ip()`（`ip -4 -o addr show scope global`，跳过 lo/docker/br-/veth）
- ⚠️ 本机有两个 IPv4（`.133` 主 + `.134` 副，DHCP 续约遗留）时探测取第一个 `.133`

### 内网 A 记录：7 个域名改 hosts 到 LAN IP（v2.5.3，2026-12-26）

**背景**：同 Wi-Fi 设备用路由器 DNS，拿到公网记录 —— 这 7 个域名 `A=101.71.37.x`（家 WAN IP，外部不通）+ `AAAA=240e:390:3cd:f3c0:…`（12-20 后失效的旧 IPv6）→ 手机优先走 IPv6 直接挂掉。
**做法**（dnshe，subdomain_id=404037）：
1. 删除 7 个域名的所有旧 `A`（101.71.37.48/144/176/192 四条重复，历史遗留）+ `AAAA` → 共 35 条
2. 新建 `A 192.168.31.133`（TTL 60）
3. `config/env.toml` 里对应 **14 条 `[[domains]]`**（`1panel`/`1panel-a`、`ant`/`ant-a`、`api`/`api-a`、`maistudy`/`maistudy-a`、`mcphub`/`mcphub-a`、`mcphub1`/`mcphub1-a`、`sup`/`sup-a`）设 `enabled = false`，防守护进程改回公网 IP
- 域名：`1panel / ant / api / maistudy / mcphub / mcphub1 / sup`（`.ptrel.cc.cd`）
- 验证：`dig @192.168.31.1 <d>.ptrel.cc.cd` → 192.168.31.133（AAAA 空）；`curl --resolve <d>:4443:192.168.31.133 https://<d>:4443/` → 200/303（证书可信）
- ⚠️ 端口：1panel/ant/maistudy/sup **仅 4443**；api/mcphub/mcphub1 还有 443
- ⚠️ 外网：这 7 个本来就不通（无 443 出口 + 无 IPv6），所以没损失；`*.ptrel.de5.net` 变体未改（本机 nginx 也无对应 server 块）
- ⚠️ 以后若恢复 IPv6 想走公网：把这 14 条 `[[domains]]` 重新 `enabled = true` 并删掉那条 `192.168.31.133` 的 A 记录
- ⚠️ 批量改 DNS 前**先停 `ddns-ipv6`**（dnshe 限速 ~60 次/分钟，守护进程会抢配额刷 429）；改完再启；API 偶发 TLS 握手超时（重试即可）

### 证书（2026-12-25 处理）

- 本机这 12 个站点的 `ssl_certificate` 原指向 `/etc/nginx/ssl/ptrel_fullchain.crt` —— **2026-11-19 已过期**、SAN 只有 5 个名字 → 已重新分配：
  - `ddns-webui.conf` → `ddns_ptrel_cc_cd_fullchain.crt`（LE，2027-01-24）
  - `maiapi.conf` / `maiapi.ptrel.cc.cd.conf` / `maiapi1` / `maiapi2` → `maiapi_multi_cc_cd_fullchain.crt`（LE，2027-01-18，SAN 含 cem/maiapi/maiapi1/maiapi2/postsup）
  - `git.ptrel.cc.cd.conf` → `git_ptrel_cc_cd_fullchain.crt`（LE，2027-02-15）＋反代改 `https://127.0.0.1:3103` + `proxy_ssl_verify off`（gitea 自身 PROTOCOL=https，用 http 反代会 400）
  - 其余 7 个（1panel/ant/api/maistudy/mcphub/mcphub1/sup）→ 用 **`ptrel_multi_cc_cd_fullchain.crt`**（2026-12-25 在中转机 acme.sh 用 `--dns dnshe` 一次签的 7 域名 SAN 证书，LE，2027-03-25；`--install-cert` 落到中转机同名路径，本机是拷贝副本）
    - ⚠️ 这些站点多数 **listen 4443**（不是 443）；`api.ptrel.cc.cd` 的 server 块在 `maiapi.conf` 里（不在独立文件）
    - ⚠️ `maistudy.ptrel.cc.cd` 反代 127.0.0.1:8700，而 mai_study_code_agent 原来 `port=0` 随机 → 已把 `plugins/mai_study_code/agent_config.toml` 顶层 `port = 8700` 固定
  - `[local_access.services]` 里 `dsh.ptrel.cc.cd` / `dsh2.ptrel.cc.cd` → `dsh_ptrel_cc_cd_fullchain.crt` / `dsh2_ptrel_cc_cd_fullchain.crt`（LE，2027-01-18 / 2027-03-25）
  - 上述 LE 证书都从 中转机 `/etc/nginx/ssl/` 拷到本机（acme 续期在 中转机，**本机副本不会自动更新**）
- ⚠️ `/etc/hosts` 原有手工条目 `47.98.244.173 git.ptrel.cc.cd` 会先命中（文件顺序在前）→ 已删（备份 `/etc/hosts.bak-20261225-gitline`）
- ⚠️ 改完 nginx 配置要 `nginx -s reload` 才生效（只 `nginx -t` 不够）
- ⚠️ `nsswitch.conf` 是 `resolve … files` → 改 hosts 后 `resolvectl flush-caches` 或用 `getent ahostsv4` 验证

### 健壮性

- 幂等：内容没变不写盘、不 reload
- 写 nginx 前备份 `.bak`；`nginx -t` 失败 → **回滚 nginx + 回滚本轮 hosts**、不 reload、`[LOCAL] [ERROR]`
- 启用前预检 cert/key 存在，缺文件直接报错不落盘
- `enabled = false` → 删 hosts 区块 + 删生成文件 + reload

### API

- `GET /api/local-access` → 状态（enabled、services、last 快照、hosts_block / nginx_conf_text 预览）
- `POST /api/local-access/toggle` body `{"enabled": bool}` → `save_config` + 立即 `apply`

### ⚠️ 坑

1. **`forwarded_for` 不能用 127.0.0.1**：`dsh-postapi-bridge` 用 `X-Forwarded-For` 末跳 IP 做登录会话的 IP/24 指纹；本地 nginx 发 127.0.0.1 会让「本地登录」和「公网登录」的会话互相踢。用局域网 IP（当前 `192.168.31.133`）。
2. **切开关后几十秒才生效**：`/etc/nsswitch.conf` 是 `resolve … files`（systemd-resolved 在前），DNS TTL 60s 内 `getent`/`curl` 可能还看到旧 IP → 等 TTL 或 `resolvectl flush-caches`。
3. **WebUI 任何保存都会 `save_config()` 整份重写 `env.toml`（丢注释）**：已补 `[certs]`/`[local_access]` 段序列化不会丢段，但注释会没。改配置前先备份 `env.toml`。
4. `*.ptrel.de5.net` 证书拷自中转机（`/etc/nginx/ssl/ptrel_de5_net_fullchain.crt|.key`，2027-02-15 到期，**不自动续期**）；`[certs]` 目前没监控它俩。

## ds 说
- 2026-12-26 (v2.5.3 DNS 改内网): 同 Wi-Fi 访问不了 7 个域名 → dnshe 删 A(4条重复)+AAAA 改 A=192.168.31.133；env.toml 14 条 [[domains]] enabled=false 防改回。路由器 IPv6 排查结论：小米 RD15 WAN=DHCP 却配 pppoev6→改 native/pi_relay/dhcpv6 都 up:false（上游 ZTE 光猫不下发），现停在 native；hosts 内网 DNS 方案（v2.5.2）仍在，不冲突。
- 2026-12-26 (v2.5.2 内网 DNS): 新增 [local_access].lan_dns_hosts/lan_dns_pidfile/lan_ip；守护进程写 /etc/dnsmasq.d/ddns-lan.hosts（18 域名 → 本机 LAN IP），supervisor 程序 dnsmasq-lan（dnsmasq interface=enp3s0+bind-dynamic+except-interface=lo，no-hosts，上游 223.5.5.5/119.29.29.29/192.168.31.1）。同 Wi-Fi 设备把 DNS 设为 192.168.31.133 即走内网直连（443/4443 端口不变）。
- 2026-12-25 (v2.5.1 hosts_only + 证书): 新增 [[local_access.hosts_only]]（本机已有 nginx 站点的域名只写 hosts→127.0.0.1，不生成 server 防 server_name 冲突）；把 12 个站点的过期证书 ptrel_fullchain.crt(2026-11-19) 换成 LE（ddns/maiapi* 多域名/git）或 mai.crt 自签；git 反代改 https+proxy_ssl_verify off；删 hosts 里旧的 47.98.244.173 git.ptrel.cc.cd 手工行；nginx 要 reload。
- 2026-12-25 (v2.5 本机直连 local_access): 新增 app/local_access.py + app/routes/api_local_access.py；daemon 主循环 30s apply。写 /etc/hosts 标记区块 + /etc/nginx/conf.d/ddns-local.conf（map connection_upgrade + 5 个 443 server），幂等、nginx -t 失败回滚、enabled=false 清理。⚠️点：forwarded_for 必须用 LAN IP（192.168.31.133）不能用 127.0.0.1（postapi 会话 IP 指纹）；nsswitch resolve 在 files 前导致切换后 TTL 内看到旧 IP；save_config() 重写 env.toml 会丢注释（已补 [certs]/[local_access] 序列化防丢段）。
- 2026-08-27 (v2.3 证书监控): app/certs.py 设计取舍——①用内置 DER 解码而非 ssl._ssl._test_decode_cert（私有 API + 需落临时文件）；②握手不校验链（CERT_NONE），自签服务也纳入监控；③告警按天去重存 _ALERT_DATE_MAP（进程级，重启后首轮会重新告警一次，可接受）；④certs 检查独立计时挂主循环，异常只 log 不抛，绝不影响 DNS 主流程。⑤issuer 字段现返回 None（CERT_NONE 下 getpeercert() 为空 dict，属预期；前端显示 '-'）。首轮实测 14 目标全绿，最紧 78 天(.asia 系+cv)。新增域名上证书后记得在 [certs].targets 补一行。
- 2026-08-15 (maiapi1 删 AAAA): 用户 Mac 访问 maiapi1.ptrel.cc.cd ERR_CONNECTION_CLOSED（IPv6 直连路径问题，请求未达服务器但 maiapi2 正常）。已删 dnshe AAAA 记录 + ddns `maiapi1-aaaa` 配置，强制走阿里云 IPv4。权威/8.8.8.8 确认无 AAAA。maiapi2 保留双栈。
- 2026-08-15 (newapi 公告改 cc.cd): new-api → maiapi1.ptrel.cc.cd/v1/、new-api2 → maiapi2.ptrel.cc.cd/v1/（options 表 Notice/ServerAddress/passkey.rp_id）。原因：newapi.ptrel.asia 未备案被拦，改走已通的 cc.cd 地址。
- 2026-08-15 (maiapi 走 cc.cd): maiapi1/maiapi2.ptrel.cc.cd 接入阿里云 HTTPS（复用 newapi3100/3102 frp TCP 隧道 + cc.cd 通配符证书）。原因：ptrel.asia 未备案被拦。废弃 frp `maiapi2` https 隧道（frps 无 vhostHTTPSPort）。IPv4 走阿里云、IPv6 走直连双栈共存。
- 2026-08-15 (PostSup 部署): postsup.ptrel.asia 部署完成。⚠️ 坑：① 5013 被 supervisor-webui 占用→改 5014 ② supervisor_dir 改本机路径 ③ go build 需代理（GOPROXY=goproxy.cn）。frp 隧道 postsup5014(55014)。完整链路 https://postsup.ptrel.asia 验证通过。
- 2026-08-15 (HTTP/2禁用): 阿里云 nginx **全局禁用 HTTP/2**（6 个 conf 共 10 处 `listen 443/8443 ssl http2` → `listen ... ssl`），因 Rikka Hub(okhttp) 与 HTTP/2+反代连接复用有偶发 `Connection reset` 兼容问题。HTTP/1.1 高频 20/20 稳定。备份在 `/etc/nginx/backup/20260815_http2/`。ALPN 不再协商 h2。⚠️ 后续新增反代配置**不要带 http2**。
- 2026-08-15 (napcat30 恢复): napcat30 容器 8/14 被 SIGKILL(137) 后未自动拉起（restart=unless-stopped 失效），`docker start` 恢复。napcat27/25 按需移除（`docker stop && rm`）。清理失效 nginx 配置 `napcat_na`/`napcat_hilda`（下划线旧域名，dnshe 已改连字符，无 DNS 记录）→ 备份至 `/etc/nginx/conf.d/old_20260815/`。⚠️ **WebUI 访问坑**：napcat WebUI 是 HTTP 服务，frp 隧道(56128→6128)是 TCP 纯隧道，**必须用 `http://47.98.244.173:56128/webui/` 访问**，用 https 会握手失败(Connection reset)。本机 nginx 443/4443 已有大量 `conflicting server name`/`protocol options redefined` 警告（mcphub.conf 与 mcphub.ptrel.cc.cd.conf 等重复），待清理。
- 2026-08-15 (gitea): git.ptrel.asia 阿里云 HTTPS 完成。⚠️ 坑：gitea 自身 PROTOCOL=https，nginx 反代必须 `proxy_pass https://` + `proxy_ssl_verify off`，用 http 会 400。gitea DOMAIN/ROOT_URL/SSH_DOMAIN 已切到新域名。
- 2026-08-15 (ant2api 修复): Cloud Code API 区域限制问题修复。mihomo 新增 ant2api-SG 分组强制走新加坡节点 + googleapis.com 域名规则。✅ 域名调用恢复。
- 2026-08-15 (newapi 双实例): newapi.ptrel.asia + newapi2.ptrel.asia 走通阿里云 HTTPS 方案（A 记录 + acme DNS 证书 + nginx 443 反代 frp 端口）。容器/frp 隧道未动，仅新增域名访问层。访问 https://newapi.ptrel.asia / https://newapi2.ptrel.asia
- 2026-08-15 (ant.ptrel.asia): Antigravity 2 API 域名访问配置完成。A 记录(手动,47.98.244.173) + acme.sh DNS 验证证书(自动续期至 2026-10-13) + 阿里云 nginx 443 反代 58045(frp→本机8045)。访问 https://ant.ptrel.asia。⚠️ 该 A 记录指向阿里云固定 IP，勿加 DDNS（会覆盖成本机 NAT IP）。
- 2026-08-15 (安全事件): GitHub push protection 拦截——AccessKey 曾误写入 doc/aliyun.md 和 skill/skill.md（被 git 跟踪），已 `git reset --soft` 回退、清除密钥、重新提交推送。**教训：任何密钥只进 config/env.toml 与 skill/secret.md（gitignore），禁止写入会被 git 跟踪的文档/skill**。若密钥曾进过远端历史需轮换。
- 2026-08-15: 同步全局 skill `/main/skill/ddns-ipv6.md`。修正 supervisor 部署路径为 `/main/server/supervisor/conf.d/`（经 /etc/supervisord.conf include 加载），废弃旧 WebUI 独立进程描述。记录当前 dnshe 400 创建 AAAA 失败问题（影响 ant2api 等新增域名），待跟进。
- 2026-08-15 (下午): 修复 400 根因（napcat 下划线→连字符）；全域名双栈（A+AAAA）；/domains 页面合并双栈行；开始新增阿里云 provider（app/aliyun_dns.py 已建、core.py 已分发，`_check_and_update_domain_aliyun` 待实现）。阿里云 AccessKey 与 ptrel.asia 域名信息见上文"阿里云云解析支持"章节。
- 2026-05-23: v2.0 重构完成，新增 FastAPI WebUI，支持多域名管理、用户认证、操作日志。
  - 核心逻辑从 ddns.py 提取到 app/core.py，供守护进程和 WebUI 共用
  - 配置从单域名扩展为多域名数组 [[domains]]
  - SQLite 存储操作日志和域名状态快照
  - 前端使用 Apple/macOS 风格毛玻璃 UI，支持暗黑模式
  - 两个 Supervisor 进程独立运行，互不阻塞
  - Nginx HTTPS 反向代理已配置，域名 ddns.ptrel.cc.cd
  - 已注册子域名 ddns.ptrel.cc.cd 并加入 DDNS 监控
  - 已添加"创建子域名"功能，可直接通过 dnshe API 注册子域名
  - 已添加 API 调用计数 + 速率限制保护（30次/小时）
  - 仪表盘添加 Chart.js 折线图展示 API 调用趋势
  - 超出限制时自动跳过，日志记录警告，不缓存积压
- 2026-05-24: v2.0.1 修复多个问题
  - 修复日志时间显示 UTC 而非北京时间的问题（app/core.py, app/models.py, ddns.py）
  - 修复 dnshe API update 接口 name 参数导致的 Record conflict 错误
  - 修复 maiapi 域名 record_name 配置为子域名前缀而非完整域名的问题
  - 修复 update_dns_record 中非数字 record_id 无法正确查询数字 id 的问题
  - 优化 doc/dnshe/api.md 文档，删除原始杂乱内容，补充实测发现的 API 问题
  - 编辑 DNS 记录时添加详细调试信息显示
  - 导航栏标题添加版本号 v2.0.1
  - 修复前端直接调用 dnshe API 的 CORS 问题，改为后端代理
  - 修复数据库文件权限导致的 readonly 错误
  - 修复 update_dns_record 完全放弃 dnshe update 接口（有 bug），改为先删后建
  - 域名管理表格添加列排序功能
  - 所有错误提示改为友好模态框弹窗
  - 添加网站 SVG 图标
  - 添加 Cache-Control 禁用浏览器缓存
  - 优化编辑响应速度，移除多余的 API 调用
