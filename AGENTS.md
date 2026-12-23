# 项目开发规范

1. 使用 uv 管理 Python 依赖，并使用国内清华源下载相关依赖。
2. 后端统一使用 FastAPI。
3. 数据库使用 PostgreSQL,我已经在当前项目.env文件中写了postresql变量请依据该变量连接数据库。
4. 向量数据库使用 Milvus Standalone，我已经在当前项目.env文件中写了MILVUS_URI,MILVUS_DB_NAME,MILVUS_COLLECTION_NAME等变量，请据此连接。
5. 异步任务使用 Celery + Redis，我已经在当前项目.env文件中写了REDIS_URL，CELERY_BROKER_URL，CELERY_RESULT_BACKEND，CELERY_QUEUE=enterprise等变量，请据此连接。
6. 图数据库使用Neo4j，我已经在当前项目.env文件中写了NEO4J_URI，NEO4J_USERNAME，NEO4J_PASSWORD，NEO4J_DATABASE等变量，请据此连接。
7. 存储容器使用MINIO，我已经在当前项目.env文件中写了MINIO_ENDPOINT，MINIO_ACCESS_KEY，MINIO_SECRET_KEY，MINIO_BUCKET_NAME，MINIO_SECURE等变量，请据此连接。
8. 禁止在代码中硬编码 API Key。
9. 所有新增接口必须包含异常处理。
10. 修改代码后必须运行相关测试。
11. 未经授权不得修改生产环境配置。
12. 我已经在当前项目.env文件中写了git_token和git_repository，每次修改代码后推送最新代码至远程仓库，如果git_repository中的仓库在远程不存在请创建该仓库。
13. linux系统中不要执行sudo命令，需要执行该命令时通知我，由我手动执行。