#!/usr/bin/env bash
# 在本机运行，把当前提交（HEAD）部署到韩国轻量服务器。用法见 README「部署」。
#
#   deploy/deploy.sh            部署
#   deploy/deploy.sh --dry-run  只打印将执行的步骤和服务器上要跑的脚本，不连服务器
#
# 可用环境变量覆盖：VOCAKIN_SSH（默认 root@43.108.20.246）、VOCAKIN_NGINX_CONF_DIR（默认 /etc/nginx/conf.d）、
# CERTBOT_EMAIL（首次签证书且服务器上还没有 certbot 账户时用）。
#
# 重复运行结果一致；任何一步失败立即停止。只写一个 nginx 文件 <conf.d>/vocakin.orz.md.conf，
# 文件里带 managed-by 标记，nginx -t 不通过就恢复原样，不碰其他站点的配置。

set -euo pipefail

HOST="${VOCAKIN_SSH:-root@43.108.20.246}"
DOMAIN="vocakin.orz.md"
PUBLIC_IP="43.108.20.246"
REMOTE="/opt/vocakin"
CONF_DIR="${VOCAKIN_NGINX_CONF_DIR:-/etc/nginx/conf.d}"
WEBROOT="/var/www/certbot"
RTC_PORT_MIN=40000
RTC_PORT_MAX=40100
APP_UID=10001  # 与 deploy/Dockerfile 里的 vocakin 用户一致
MARKER="# managed-by: vocakin deploy.sh"

DRY=0
case "${1:-}" in
  --dry-run) DRY=1 ;;
  "") ;;
  *) echo "用法：$0 [--dry-run]" >&2; exit 2 ;;
esac

REPO="$(git -C "$(dirname "$0")" rev-parse --show-toplevel)"
SHA="$(git -C "$REPO" rev-parse HEAD)"

step() { printf '\n==> %s\n' "$*"; }

# 在服务器上执行从标准输入读到的脚本。dry-run 时只打印脚本。
remote() {
  local desc="$1" script
  script="set -euo pipefail
REMOTE='$REMOTE' DOMAIN='$DOMAIN' CONF_DIR='$CONF_DIR' WEBROOT='$WEBROOT' MARKER='$MARKER'
$(cat)"
  step "$desc"
  if ((DRY)); then
    printf '%s\n' "$script" | sed 's/^/    | /'
    return 0
  fi
  ssh "$HOST" bash -s <<<"$script"
}

step "部署提交 $SHA 到 $HOST（$DOMAIN）"
if [[ -n "$(git -C "$REPO" status --porcelain)" ]]; then
  echo "注意：工作区有未提交的改动，部署的是 HEAD，不含这些改动。"
fi

remote "检查服务器环境：docker、docker compose、nginx、certbot，nginx 现有配置可用且会加载 $CONF_DIR/*.conf" <<'EOF'
for cmd in docker nginx certbot curl; do
  command -v "$cmd" >/dev/null || { echo "服务器上缺少 $cmd" >&2; exit 1; }
done
docker compose version >/dev/null || { echo "服务器上缺少 docker compose 插件" >&2; exit 1; }
nginx -t 2>/dev/null || { echo "服务器 nginx 现有配置就不通过 nginx -t，先修好再部署" >&2; nginx -t; exit 1; }
full_conf="$(nginx -T 2>/dev/null)"
grep -Eq "^\s*include\s+$CONF_DIR/\*\.conf;" <<<"$full_conf" \
  || { echo "nginx 没有加载 $CONF_DIR/*.conf，请用 VOCAKIN_NGINX_CONF_DIR 指定站点配置目录" >&2; exit 1; }
dst="$CONF_DIR/$DOMAIN.conf"
if [ -f "$dst" ] && ! grep -qF "$MARKER" "$dst"; then
  echo "$dst 已存在且不是本脚本写的，不覆盖" >&2; exit 1
fi
others=$(grep -rlE "server_name[^;]*[[:space:]]$DOMAIN[[:space:];]" /etc/nginx 2>/dev/null | grep -vxF "$dst" || true)
if [ -n "$others" ]; then
  echo "这些文件已经声明了 $DOMAIN，不部署以免冲突：" >&2; echo "$others" >&2; exit 1
fi
echo "环境检查通过"
EOF

step "同步代码：git archive HEAD → $HOST:$REMOTE/app（旧版本留在 app.prev）"
if ((DRY)); then
  echo "    git archive --format=tar HEAD | ssh $HOST 解包到 $REMOTE/app.new，再替换 $REMOTE/app"
else
  git -C "$REPO" archive --format=tar HEAD | ssh "$HOST" "set -euo pipefail
    rm -rf '$REMOTE/app.new' && mkdir -p '$REMOTE/app.new'
    tar -x -C '$REMOTE/app.new'
    echo '$SHA' > '$REMOTE/app.new/REVISION'
    rm -rf '$REMOTE/app.prev'
    if [ -d '$REMOTE/app' ]; then mv '$REMOTE/app' '$REMOTE/app.prev'; fi
    mv '$REMOTE/app.new' '$REMOTE/app'"
fi

step "服务器 .env：已存在就保留；不存在则生成随机主密钥并提示输入管理员账号"
if ((DRY)); then
  echo "    若 $REMOTE/.env 不存在：本机生成 VOCAKIN_SECRET_KEY，提示输入管理员用户名和密码，经 ssh 标准输入写入（权限 600）"
  echo "    同时写入 VOCAKIN_COOKIE_SECURE=1、VOCAKIN_PUBLIC_IP=$PUBLIC_IP、VOCAKIN_RTC_PORT_MIN/MAX=$RTC_PORT_MIN/$RTC_PORT_MAX"
elif ssh "$HOST" "test -f '$REMOTE/.env'"; then
  echo "    已存在，保留不动"
else
  read -r -p "管理员（家长）用户名 [parent]: " admin_user
  admin_user="${admin_user:-parent}"
  while :; do
    read -r -s -p "管理员密码（至少 8 位，不含单引号）: " admin_pass; echo
    read -r -s -p "再输入一次: " admin_pass2; echo
    if [[ "$admin_pass" != "$admin_pass2" ]]; then echo "两次不一致"; continue; fi
    if (( ${#admin_pass} < 8 )) || [[ "$admin_pass" == *"'"* ]]; then echo "不符合要求"; continue; fi
    break
  done
  secret="$(head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n')"
  # 主密钥和密码只经 ssh 标准输入传过去，不出现在命令行和本机文件里
  ssh "$HOST" "set -euo pipefail; umask 077; mkdir -p '$REMOTE'; cat > '$REMOTE/.env.tmp'; mv '$REMOTE/.env.tmp' '$REMOTE/.env'" <<ENV
# 由 deploy.sh 首次部署时生成。主密钥设定后不要更换，否则已保存的 API key 无法解密。
VOCAKIN_SECRET_KEY='$secret'
VOCAKIN_ADMIN_USERNAME='$admin_user'
VOCAKIN_ADMIN_PASSWORD='$admin_pass'
VOCAKIN_COOKIE_SECURE=1
VOCAKIN_PUBLIC_IP=$PUBLIC_IP
VOCAKIN_RTC_PORT_MIN=$RTC_PORT_MIN
VOCAKIN_RTC_PORT_MAX=$RTC_PORT_MAX
ENV
  unset secret admin_pass admin_pass2
  echo "    已生成 $REMOTE/.env"
fi

step "本机构建镜像并上传（服务器可用内存约 460MB 且无 swap，在服务器上构建会挤占同机其他站点）"
if ((DRY)); then
  echo "    docker build -f deploy/Dockerfile -t vocakin:$SHA -t vocakin:latest $REPO"
  echo "    docker save vocakin:latest | gzip | ssh $HOST 'gunzip | docker load'"
else
  docker build -f "$REPO/deploy/Dockerfile" -t "vocakin:$SHA" -t vocakin:latest "$REPO"
  remote_id="$(ssh "$HOST" "docker image inspect --format '{{.Id}}' vocakin:latest 2>/dev/null || true")"
  if [[ "$remote_id" == "$(docker image inspect --format '{{.Id}}' vocakin:latest)" ]]; then
    echo "    服务器上已是同一镜像，跳过上传"
  else
    docker save vocakin:latest | gzip -1 | ssh "$HOST" 'gunzip | docker load'
  fi
fi

remote "启动容器（不在服务器上构建），等 /api/health 返回 200" <<EOF
mkdir -p "\$REMOTE/data"
chown $APP_UID:$APP_UID "\$REMOTE/data"
cd "\$REMOTE/app"
VOCAKIN_HOME="\$REMOTE" docker compose -f deploy/docker-compose.yml up -d --no-build
for i in \$(seq 1 45); do
  if curl -fsS http://127.0.0.1:8770/api/health >/dev/null 2>&1; then echo "应用已就绪"; exit 0; fi
  sleep 2
done
echo "90 秒内 /api/health 没有返回 200，最近日志：" >&2
VOCAKIN_HOME="\$REMOTE" docker compose -f deploy/docker-compose.yml logs --tail 80 >&2
exit 1
EOF

# 放置 nginx 配置：内容没变就不动；nginx -t 不通过则恢复原文件（或删除新文件）后停止
install_conf() {
  remote "放置 nginx 配置 $1 → $CONF_DIR/$DOMAIN.conf，nginx -t 通过后 reload" <<EOF
src="\$REMOTE/app/deploy/nginx/$1"
dst="\$CONF_DIR/\$DOMAIN.conf"
if [ -f "\$dst" ] && cmp -s "\$src" "\$dst"; then echo "配置未变化"; exit 0; fi
backup=""
if [ -f "\$dst" ]; then backup="\$(mktemp)"; cp -p "\$dst" "\$backup"; fi
cp "\$src" "\$dst"
if ! nginx -t; then
  if [ -n "\$backup" ]; then mv "\$backup" "\$dst"; else rm -f "\$dst"; fi
  echo "nginx -t 未通过，已恢复原配置，部署停止" >&2
  exit 1
fi
[ -z "\$backup" ] || rm -f "\$backup"
systemctl reload nginx
echo "nginx 已加载新配置"
EOF
}

if ((DRY)); then
  step "证书：/etc/letsencrypt/live/$DOMAIN/ 不存在时先放引导版配置，用 certbot --webroot 签发"
  cert_exists=0
else
  if ssh "$HOST" "test -f '/etc/letsencrypt/live/$DOMAIN/fullchain.pem'"; then cert_exists=1; else cert_exists=0; fi
fi

if ((!cert_exists)); then
  install_conf "$DOMAIN.bootstrap.conf"
  email_arg="--register-unsafely-without-email"
  [[ -n "${CERTBOT_EMAIL:-}" ]] && email_arg="--email $CERTBOT_EMAIL"
  remote "用 certbot webroot 方式首次签发证书（不改 nginx 配置文件，续期后自动 reload nginx）" <<EOF
mkdir -p "\$WEBROOT"
certbot certonly --webroot -w "\$WEBROOT" -d "\$DOMAIN" --non-interactive --agree-tos $email_arg \
  --deploy-hook "systemctl reload nginx"
EOF
fi

install_conf "$DOMAIN.conf"

step "从本机检查 https://$DOMAIN/api/health"
if ((DRY)); then
  echo "    curl -fsS https://$DOMAIN/api/health"
else
  curl -fsS "https://$DOMAIN/api/health" && echo
fi

step "完成。还需在阿里云轻量服务器控制台的防火墙放行 UDP $RTC_PORT_MIN-$RTC_PORT_MAX（WebRTC 直连用；不放行时浏览器会自动改走备用线路）"
