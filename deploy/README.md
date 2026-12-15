# GCP 3 人隔离调研部署指南

本目录用于在单台 GCP Compute Engine Linux VM（推荐亚洲区 `e2-small`，约 2GB 内存）上一键拉起 **3 个完全隔离的学习工作台实例**（`u1` / `u2` / `u3`），自带 HTTPS、访问口令、API 配置锁定与基础限流。

## 1. 创建 GCP 虚拟机（台湾区示例）

```bash
gcloud compute instances create hci-demo \
  --zone=asia-east1-b \
  --machine-type=e2-small \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=20GB \
  --tags=http-server,https-server
```

确保防火墙放行 TCP `80` 和 `443` 端口（勾选 Allow HTTP / HTTPS traffic）。

## 2. 在虚拟机安装 Docker 并拉取代码

```bash
gcloud compute ssh hci-demo --zone=asia-east1-b
# 在虚拟机内执行：
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
# 重新登录后：
git clone https://github.com/KasuAri27/HCIProject.git
cd HCIProject/deploy
```

## 3. 配置 `.env` 并启动

```bash
cp .env.example .env
# 生成访问口令哈希（把结果填进 .env 的 DEMO_PASS_HASH）
docker run --rm caddy:2-alpine caddy hash-password --plaintext '你的调研口令'
# 编辑 .env，填入 LLM_API_KEY、DOMAIN_SUFFIX（如 <外部IP>.nip.io）与 DEMO_PASS_HASH
nano .env
# 可选：把准备好的演示课件放进 deploy/seed-library/，3 个实例首次启动会自动各复制一份
mkdir -p seed-library
# 启动全部服务
docker compose up -d --build
```

启动后把 3 条专属链接与统一访问口令发到群里即可（每人认领一个编号，笔记、对话与星空进度互不干扰）：
- `https://u1.<外部IP>.nip.io`
- `https://u2.<外部IP>.nip.io`
- `https://u3.<外部IP>.nip.io`
