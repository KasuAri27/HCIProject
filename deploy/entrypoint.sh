#!/bin/sh
set -e

mkdir -p "${LEARN_LIBRARY_DIR:-/data/library}" \
         "${LEARN_ORIGINALS_DIR:-/data/originals}" \
         "${LEARN_BACKUP_DIR:-/data/backups}"

# 若预置了样例资料目录且当前实例资料库为空，则复制一份独立副本供该受试者使用
if [ -d "/seed-library" ] && [ -z "$(ls -A "${LEARN_LIBRARY_DIR:-/data/library}" 2>/dev/null)" ]; then
  cp -r /seed-library/. "${LEARN_LIBRARY_DIR:-/data/library}/" || true
fi

# 启动前执行建库与扫描初始化
python -c "from app import web; web.bootstrap()"

# SQLite + 进程内后台解析线程必须使用单 worker 多线程模式，避免写锁与状态分裂
exec gunicorn \
  --workers 1 \
  --threads 4 \
  --timeout 240 \
  --bind 0.0.0.0:5000 \
  app.web:app
