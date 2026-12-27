#!/bin/sh
# Create .env with random passwords. Never overwrites an existing file.
set -eu
cd "$(dirname "$0")/.."
[ ! -e .env ] || { echo ".env đã có, giữ nguyên"; exit 0; }
umask 077
sed -e "s/^POSTGRES_PASSWORD=/&$(openssl rand -hex 16)/" -e "s/^MCP_READ_TOKEN=/&$(openssl rand -hex 16)/" \
    -e "s/^MCP_WRITE_TOKEN=/&$(openssl rand -hex 16)/" -e "s/^STAFF_KEY=/&$(openssl rand -hex 6)/" .env.example > .env
echo "Đã tạo .env. Hãy điền OPENAI_API_KEY."
