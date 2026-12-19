#!/usr/bin/env bash
# muse2tgbot 一键安装：bash install.sh [域名]
# 域名可选，如 bot.example.com（需先把 A 记录指向本机）；不填则只装机器人不开 HTTPS。
set -e
DOMAIN="${1:-}"
apt-get update -y && apt-get install -y python3 nginx certbot python3-certbot-nginx curl
mkdir -p /opt/tgbot
cp "$(dirname "$0")/bot.py" /opt/tgbot/bot.py
if [ ! -f /opt/tgbot/config.json ]; then
  cp "$(dirname "$0")/config.example.json" /opt/tgbot/config.json
  echo "已生成 /opt/tgbot/config.json，请填 owner_ids 与 targets"
fi
if [ ! -f /opt/tgbot/env ]; then
  read -rsp "粘贴 BotFather 给的机器人 Token（输入不显示）: " TOKEN; echo
  KEY=$(python3 -c "import secrets;print(secrets.token_urlsafe(32))")
  printf 'BOT_TOKEN=%s\nPOST_API_KEY=%s\nPOST_API_PORT=8787\n' "$TOKEN" "$KEY" > /opt/tgbot/env
  chmod 600 /opt/tgbot/env
  echo "发帖接口密钥 POST_API_KEY: $KEY"
  echo "请把上面这串密钥存入 Muse 安全存储（自定义连接器，Bearer 头），不要发到聊天里"
fi
cat > /etc/systemd/system/tgbot.service <<'EOF'
[Unit]
Description=muse2tgbot
After=network.target
[Service]
WorkingDirectory=/opt/tgbot
EnvironmentFile=/opt/tgbot/env
ExecStart=/usr/bin/python3 /opt/tgbot/bot.py
Restart=always
RestartSec=3
[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload && systemctl enable tgbot && systemctl restart tgbot
sleep 2; curl -s http://127.0.0.1:8787/health; echo
if [ -n "$DOMAIN" ]; then
  cat > /etc/nginx/sites-available/tgbot <<EOF
server {
    listen 80;
    server_name $DOMAIN;
    client_max_body_size 64m;
    location / { proxy_pass http://127.0.0.1:8787; proxy_set_header Host \$host; }
}
EOF
  ln -sf /etc/nginx/sites-available/tgbot /etc/nginx/sites-enabled/tgbot
  nginx -t && systemctl reload nginx
  certbot --nginx -d "$DOMAIN" --agree-tos --register-unsafely-without-email --redirect || \
    echo "证书申请失败：若 HTTP 验证被防火墙挡，改用 DNS 验证：certbot certonly --manual --preferred-challenges dns -d $DOMAIN"
fi
systemctl is-active tgbot
