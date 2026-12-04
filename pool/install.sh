#!/bin/sh
# Install / update the WorkBuddy pool on a Linux machine (systemd --user). Run from the copied pool dir:
#   sh install.sh <listen-ip:port>
# Accounts = the CodeBuddy CLI sign-ins on this machine: the default one is added; for more, sign a second CLI in
# under another HOME and add its auth_dir (and the account's nickname) to ~/wb-pool/config.json.
set -eu
HOME_DIR="$HOME/wb-pool"
LISTEN="${1:-127.0.0.1:8795}"
mkdir -p "$HOME_DIR" "$HOME/.config/systemd/user"
cp "$(dirname "$0")/wb_pool.py" "$HOME_DIR/wb_pool.py"
if [ ! -s "$HOME_DIR/key" ]; then
    umask 077
    python3 -c 'import secrets; print(secrets.token_hex(32))' > "$HOME_DIR/key"
fi
chmod 600 "$HOME_DIR/key"
if [ ! -s "$HOME_DIR/config.json" ]; then
    cat > "$HOME_DIR/config.json" <<EOF
{
  "listen": "$LISTEN",
  "accounts": [
    {"name": "main", "nickname": "", "auth_dir": "~/.local/share/CodeBuddyExtension/Data/Public/auth"}
  ]
}
EOF
fi
cat > "$HOME/.config/systemd/user/wb-pool.service" <<EOF
[Unit]
Description=WorkBuddy account pool (OpenAI-compatible) for Hermes
After=network-online.target

[Service]
ExecStart=/usr/bin/python3 $HOME_DIR/wb_pool.py
Restart=always
RestartSec=10
Nice=5

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now wb-pool.service
systemctl --user restart wb-pool.service
sleep 2
systemctl --user --no-pager status wb-pool.service | head -5
