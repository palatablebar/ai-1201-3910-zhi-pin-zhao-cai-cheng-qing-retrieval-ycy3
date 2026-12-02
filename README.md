> 本地环境准备见 [RUNNING.md](RUNNING.md)。当前执行环境不提供 Docker，不要先尝试 `docker compose`。

# 织品招采澄清检索

采购答疑窗口在处理投标人追问的织物验收、色差与补遗条款时，需要获得附公开补遗文号的投标澄清便笺。本服务包含样本登记、变更发布、查询裁决和运行回执，适合在本地进行班次重放。

## 运行演示

使用 Python 3.11。从项目根目录运行以下命令。

```sh
export PYTHONPATH=src
python3 -m tenderloom demo
python3 -m tenderloom demo --degraded
python3 -m unittest
```

第二条演示发布迟到修订、隔离坏行和撤回旧条目，输出前后决定、采用的版本和退化原因。演示使用临时目录。若环境已预置 pytest，可再运行 `pytest -q`。日常操作可用 `publish`、`hold`、`rollback`、`outcome` 和 `answer-tender` 子命令，参数接受 JSON 文件或标准输入；`tighten` 子命令依据本代际窗内误答产出定向收紧决定（详见 [接口契约](docs/SPEC.md) 的“反馈驱动的定向收紧”）。

反馈驱动的定向收紧班次重放（集中误答 → 决定收紧到哪些追问/缺支撑条款 → 新请求执行 → 同号重试沿用原答）：

```sh
export PYTHONPATH=src
python3 scripts/feedback_shift.py                         # 使用临时状态目录
python3 scripts/feedback_shift.py --state state/feedback-shift
```

也可在已登记并录入 `outcome` 的状态上直接出决定：`python3 -m tenderloom --state state tighten sample_data/feedback_shift/tighten.json`；payload 支持 `action: decide|status|release` 以及窗口、集中度与可靠支撑门槛参数。

## HTTP

```sh
docker compose up -d --build
curl -fsS http://127.0.0.1:18209/healthz
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/register.json http://127.0.0.1:18209/releases
curl -fsS -H 'Content-Type: application/json' --data-binary @sample_data/request.json http://127.0.0.1:18209/answer-tender
```

`GET /routes` 列出入口。发布目录使用带锁的原子 JSON，回执使用 WAL 模式的 SQLite，容器将状态写入专用数据卷；宿主机端口仅监听本机。HTTP 面向受信任的运营调用方，角色声明由受信任的调用方提供，服务部署在受保护的本地网络中。调用方需先核验用户身份再传入相应角色。`GET /activity` 可查看代际和当天最近的决定编号。
`POST /tightening` 按本代际窗内误答返回定向收紧名单并持久化，`GET /tightening` 查看当前代际决定；`POST /citation` 在当前可见权限下检查引文版本和修订号并回切原文。


- [接口契约](docs/SPEC.md)
- [模块与故障回归](docs/DEPTH.md)
