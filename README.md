# 地镜 · 街头电影湿镜面反光分场

北岸独立短片组在同一街口拍摄分散于不同日期的外景镜头。场记原来按地块整理照片，方向相反的镜头可能混入同一通告，换角度后旧测次仍被沿用。场务掌握的地面清场时间又在另一张表上。

服务将镜头光轴、地块开放时间、反光读数和签发通告连起来。摄影助理录入试拍，后台生成反光连续性候选组，外景统筹选择照度相近、光轴一致的试拍并占用合法时段，工作人员领取有效的通告。

## 启动

```sh
cp .env.example .env
docker compose up --build --wait
curl http://127.0.0.1:18366/health
curl http://127.0.0.1:18366/openapi.json
docker compose exec backend python -m scripts.seed_demo
```

网关端口 18366，API 19366，数据库 17866，均绑定本机。容器包括 Nginx、FastAPI、worker、PostgreSQL 和 Redis。Python 3.11 本地开发在 `backend` 安装 `requirements.txt`，设置项目名 `PROJECT_ID`、数据库 `DATABASE_URL`、Redis `REDIS_URL`、JWT 密钥 `JWT_SECRET`，运行 `uvicorn main:app` 和 `python -m core.queue_worker`。`SEED_DEMO` 控制演示播种。

| 账号 | 演示密码 | 业务权限 |
|---|---|---|
| admin | admin-hexin-demo | 调整地块开放、签发或撤销通告、查看审计 |
| operator | operator-hexin-demo | 登记镜头和反光测次、请求分组 |
| viewer | viewer-hexin-demo | 查询现场读数、分组和可用通告 |

在 `POST /auth/login` 输入上述用户名和密码换取令牌，后续 API 请求附带 `Authorization: Bearer <token>`。用种子拍摄日 `2026-11-25` 查看 `GET /reflection-takes?day=2026-11-25`。往 `POST /reflection-surveys` 发送 `{"day":"2026-11-25","threshold":0.8}`：提交时按当日已登记测次圈定样本，阈值下的分组若能当场定下就直接返回（`survey_status` 为 `complete`），否则登记为待算并返回 `job_id`，轮询 `GET /jobs/{id}` 或 `GET /reflection-surveys/{id}`。同一组里的两条正向试拍可以签发，反向试拍会被拒绝；尚未定组的分组不能签发。首次签发后，外景组从 `GET /call-sheets/{id}/dispatch` 获取行程。

## 数据和算法

- 角度（度）、亮部比、波纹强度和暖光比按当日标准差缩放，亮部列权重为 1.25。使用 Ward 层次聚类最小化合并造成的组内平方和增量。阈值定义合并边界，原始测次顺序固定，组号按首个测次 ID 排序。
- 夜戏一天可有两千条试拍：合并树按 NN-chain 顺序逐步推进，结果与一次算完全批的 `scipy`/`sklearn` 层次聚类逐位相同。切分只依赖已完成的合并，因此可以提前定组，也可以从断点继续。
- 提交时写入圈样边界（当日最大测次 ID）。此后的迟到测光记录不进本批，留待下次圈样；同一批（日期、边界、特征版本）的不同阈值共用一棵 `ward_runs` 合并树。
- 每个检查点把新增合并、邻居链和“剩余合并的最小距离”（frontier）在同一事务里写入 `ward_merges`、`ward_chain` 与 `ward_runs`。当 frontier 不低于阈值时，当下切分已是终局，直接给出结果，其余报待算。
- worker 中断后，心跳过期的任务被放回队列，从已存的合并进度接着算；已给出的分组照样可查。任务最多重试三次，失败会把对应分组标为失败。
- 分组不允许少于四个测次或少于两个镜头。新增测次后，请求签发时检查原分组的快照边界。测次按镜头、地块和表计号去重。
- 通告写入在数据库事务中处理，拦截跨轴、超清场时限、同组时段冲突、同地块冲突和同一镜头重复签发。布景条件变化时先撤销旧通告，调整开放窗口再签发。
- `backend/domain` 持有镜头、地块、分组、通告、指定时段和撤销逻辑。`ward_engine.py` 是可续算的 Ward 引擎，`surveys.py` 负责圈样、共用树和落实结果。领域 SQL 迁移约束枚举、时间与关联，`013_ward_resume.sql` 增加合并树与任务恢复所需的结构。轴枚举见 `010_scene_notes.sql` 和 `inputs.py`，角色见 `001_core.sql` 和各路由依赖。

采用仓库内 [MIT 许可证](LICENSE)。
