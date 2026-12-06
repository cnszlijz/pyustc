# CAS WebAuthn（软件 Passkey）支持

`pyustc.cas.webauthn` 为 USTC 统一身份认证（`https://id.ustc.edu.cn`）实现了
一个**纯软件的 WebAuthn authenticator**。无需硬件密钥或 Windows Hello，
即可注册并使用 ES256 Passkey 完成无密码登录。

## 1. 协议概览

USTC CAS 基于 Apereo CAS 的 WebAuthn 模块，提供 4 个端点：

| 端点 | 用途 | 是否需已登录 |
|---|---|---|
| `POST /cas/webauthn/register` | 申请注册挑战 | 是（需 TGC） |
| `POST /cas/webauthn/register/finish` | 提交 attestation | 是 |
| `POST /cas/webauthn/authenticate` | 申请登录挑战 | 否 |
| `POST /cas/webauthn/authenticate/finish` | 提交 assertion，种 TGC | 否 |

完整流程：

```
客户端                                            服务端
  │  POST register  (form: username, nickname …)   │
  │ ─────────────────────────────────────────────▶ │
  │ ◀──────── {requestId, CreationOptions, sessionToken}
  │
  │  本地生成 ES256 keypair + credential_id (32B)
  │  构造 attestationObject (CBOR, fmt="none")
  │  构造 clientDataJSON (type="webauthn.create")
  │
  │  POST register/finish  (JSON as text/plain)    │
  │ ─────────────────────────────────────────────▶ │
  │ ◀──────── success                              │

  ───────────────── 之后任意时刻 ─────────────────

  │  POST authenticate  (body: JSON string of      │
  │                      base64(32 random bytes),  │
  │                      header X-CSRF-TOKEN)      │
  │ ─────────────────────────────────────────────▶ │
  │ ◀──────── {requestId, RequestOptions}          │
  │
  │  authenticatorData = rpIdHash‖0x05‖signCount
  │  clientDataJSON    = {type:"webauthn.get", …}
  │  signature = ECDSA-SHA256(authData‖SHA256(cdj))
  │
  │  POST authenticate/finish                      │
  │ ─────────────────────────────────────────────▶ │
  │ ◀──────── Set-Cookie: SOURCEID_TGC=…           │
```

## 2. 关键协议细节

### 2.1 `/register` 请求

- Content-Type：`application/x-www-form-urlencoded;charset=UTF-8`
- Body：`username={u}&displayName={u}&credentialNickname={n}&requireResidentKey=false&sessionToken=null`

响应 `request.publicKeyCredentialCreationOptions` 中：
- `rp.id = "id.ustc.edu.cn"`
- `user.id` 为 base64url 编码的 32 字节，**必须保存**，登录时作为 `userHandle` 回传
- `pubKeyCredParams` 首选 `alg: -7`（ES256）
- `attestation: "direct"`，但实测服务端接受 `fmt: "none"`（Windows Hello 亦然）

### 2.2 `attestationObject` 构造

CBOR map：`{"fmt": "none", "attStmt": {}, "authData": <bytes>}`

`authData` 布局（注册）：

```
rpIdHash(32) ‖ flags(1)=0x45 ‖ signCount(4)=0
  ‖ aaguid(16)=0x00…0 ‖ credIdLen(2) ‖ credentialId(32) ‖ COSE_Key
```

`COSE_Key`（CBOR）：`{1: 2, 3: -7, -1: 1, -2: x(32B), -3: y(32B)}`

### 2.3 `/authenticate` 请求（混合加密）

此端点使用**混合加密**：

1. 客户端生成随机 16 字节 AES key（base64 编码）
2. 请求 body = `AES-128-ECB(key, {"username": "..."})` → base64
3. AES key 本身用服务器 RSA 公钥（PKCS#1 v1.5）加密，放入 `privateKey` 请求头
4. 请求头：`Content-Type: application/json`、`X-CSRF-TOKEN: csrfToken`、`hasCrypto: true`

**响应同样用该随机 AES key 加密**（可能多层嵌套），需递归解密：
每层 `base64 decode → AES-128-ECB decrypt → try JSON.parse`，非 JSON 则继续解下一层。

解密后得到 `{requestId, publicKeyCredentialRequestOptions: {challenge, rpId, allowCredentials}}`。

### 2.4 assertion 构造

- `authenticatorData = rpIdHash ‖ 0x05 ‖ signCount(4B big-endian)`
  - `0x05 = UP | UV`，**不带 AT**
- `clientDataJSON` 字段顺序：`type, challenge, origin, crossOrigin`（与浏览器一致）
- `signature`：对 `authenticatorData ‖ SHA256(clientDataJSON)` 做 ECDSA-SHA256，DER 编码
- `userHandle`：注册时服务端下发的 `user.id`，base64url 原样回传
- `signCount` 单调递增；服务端会据此检测凭据克隆

## 3. API 使用

### 3.1 注册（一次性）

```python
from pyustc import CASClient

async with CASClient.login_by_pwd("PB123") as client:
    passkey = await CASClient.register_passkey(client, "PB123", nickname="laptop")
    passkey.save("passkey.json")   # 私钥落盘，权限 0600
```

### 3.2 登录（之后每次）

```python
async with CASClient.login_by_passkey("passkey.json") as client:
    user = await client.get_info()
    print(user.name, user.email)
```

也可直接传 `Passkey` 实例：

```python
from pyustc import CASClient, Passkey

pk = Passkey.load("passkey.json")
async with CASClient.login_by_passkey(pk) as client:
    ...
```

### 3.3 与下游模块组合

`login_by_passkey` 返回的 `CASClient` 与 `login_by_pwd` 等价，可直接喂给
`EAMSClient.create` / `YouthService.login`：

```python
from pyustc import CASClient, EAMSClient

async with CASClient.login_by_passkey("passkey.json") as cas:
    eams = await EAMSClient.create(cas)
async with eams as client:
    print(await client.get_exams())
```

## 4. 安全注意

- `passkey.json` 内含 **PKCS#8 未加密私钥**，等价于密码。不要提交到 git，不要共享。
- 文件权限已设为 `0600`（POSIX 系统；Windows 下 `chmod` 是 no-op，由 NTFS ACL 保护）。
- `signCount` 每次登录自增并持久化。**不要在多个进程/设备间共享同一 passkey 文件**，
  否则服务端的克隆检测会判定凭据被盗。
- 若怀疑私钥泄露：在 USTC 门户删除对应昵称的 Passkey 即可作废。

## 5. 人工测试步骤

单元测试已覆盖编解码、签名、HTTP 协议（`uv run pytest tests/test_webauthn.py`）。
以下步骤验证与真实 USTC CAS 服务的端到端连通性。

### 5.1 前置

```bash
cd D:/Program/pyustc
uv sync
```

### 5.2 注册 Passkey

```bash
# 设置环境变量避免交互输入（也可让脚本提示）
set USTC_CAS_USR=你的学号
set USTC_CAS_PWD=你的统一身份认证密码

# 删除旧的 passkey.json（如果存在）
del passkey.json 2>nul

uv run examples/passkey.py
```

**预期输出**：

```
No passkey found; registering a new one (password login required).
Passkey saved to passkey.json
Logging in with passkey ...
Logged in as 张三 (PB123), email=xxx@mail.ustc.edu.cn
```

**验证点**：
1. `passkey.json` 已生成，包含 `credentialId`、`privateKeyPem`、`userHandle`、`signCount`
2. 最后一行正确显示你的姓名、学号、邮箱——说明 passkey 登录成功
3. 打开浏览器访问 https://id.ustc.edu.cn/gate/home → 安全设置 → 通行密钥管理，
   应能看到昵称 `pyustc-demo` 的新条目

### 5.3 复用 Passkey 登录

```bash
# 不需要密码了
uv run examples/passkey.py
```

**预期**：直接打印 `Logging in with passkey ...` 后接姓名邮箱，
`passkey.json` 中 `signCount` 比上次 +1。

### 5.4 与其他模块联动

```bash
uv run examples/exams.py     # 改用 login_by_passkey 后应能拉到考试安排
```

或手动改 `examples/exams.py` 中的 `CASClient.login_by_pwd()` 为
`CASClient.login_by_passkey("passkey.json")`，运行应输出本学期考试列表。

### 5.5 异常路径

| 场景 | 操作 | 预期 |
|---|---|---|
| 凭据未注册 | 删掉服务端 passkey 后登录 | `RuntimeError: WebAuthn authenticate finish failed` |
| signCount 回退 | 手动把 `passkey.json` 的 `signCount` 改小 | 服务端报克隆检测错误 |
| 网络失败 | 断网后运行 | `httpx.ConnectError` |
| 私钥损坏 | 改 `privateKeyPem` 一字符 | `cryptography` 抛 PEM 解析错 |

### 5.6 故障排查

- **服务端 401/403**：确认 `X-CSRF-TOKEN: csrfToken` 头存在；
  检查 CAS 是否改版，用浏览器 DevTools 重抓 `/cas/webauthn/authenticate` 请求对比
- **签名验证失败**：确认 `clientDataJSON` 的 `challenge` 与服务端下发完全一致
  （base64url，无填充），`origin` 为 `https://id.ustc.edu.cn`
- **attestation 被拒**：服务端策略改为强制硬件 attestation，软件方案失效，
  需改用 `fido2` 库接物理密钥（本项目当前不支持）

## 6. 实现位置

| 文件 | 职责 |
|---|---|
| `src/pyustc/cas/webauthn.py` | `Passkey` 数据类、`register()`、`authenticate()` |
| `src/pyustc/cas/client.py` | `CASClient.login_by_passkey`、`CASClient.register_passkey` |
| `examples/passkey.py` | 注册 + 登录演示 |
| `tests/test_webauthn.py` | 10 个单元测试，MockTransport，无网络 |

依赖：`cryptography`（ES256 密钥与签名）、`cbor2`（attestationObject / COSE_Key 编码）。
