[English](README.md) · [项目主页与实录](https://master-626.github.io/archive-handoff-workbench/) · [下载 v1.0.0](https://github.com/Master-626/archive-handoff-workbench/releases/tag/v1.0.0)

![数字归档移交验收工作台，右侧为真实运行截图](docs/media/cover.png)

# 数字归档移交验收工作台

给小型档案馆、工作室和离线介质维护者。面对第二块盘，回答三个问题：**原清单中的文件是否齐全？哪些字节发生了变化？第二次交付是否解决了上次的差异？** 不要求重新打包原目录，不需要账户。接收方不安装工作台也能独立重算验收结论。

## 五分钟走完两次移交

准备带 SQLite 的 Python 3.10 或更高版本，从 [Release](https://github.com/Master-626/archive-handoff-workbench/releases/tag/v1.0.0) 下载 wheel。进入下载目录，建议在虚拟环境中执行：

```sh
python -m pip install --no-index archive_handoff_workbench-1.0.0-py3-none-any.whl
ahw demo Saltline
ahw desk Saltline/sender Saltline/receiver-drift Saltline/evidence --open
```

1. 点击 **Index sender** 再点击 **Verify receiver**。示例为合成的河口录音档案，含 8 个文件。首轮得到 **6 项匹配、1 项缺失、1 项同长度改动、1 项额外**；展开路径可对照双方摘要。
2. Ctrl+C 关闭服务。执行 `ahw desk Saltline/sender Saltline/receiver-restored Saltline/evidence --open`，再点 **Verify receiver**。第二份介质 8 项全匹配，两份报告均保留。修正后的目录由样例预先准备，工作台没有修复或覆盖任何原件。
3. 下载发送方清单和回执；把清单的**内容摘要**通过独立可信渠道交给接收方。不要用下载文件本身的 SHA-256 代替内容摘要。

![第二次移交验收通过；证据区同时保留曾经拒收的记录](docs/media/restored-receipt.png)

## 两台离线机器也能用

发送端：

```sh
ahw scan Saltline/sender Saltline/evidence/s.db --max-files 2
ahw status Saltline/evidence/s.db
ahw resume Saltline/evidence/s.db
ahw export Saltline/evidence/s.db Saltline/evidence/s.json
```

把 `s.json` 交给接收方，**不传本机数据库**。接收端单独扫描第一份交付并出具回执：

```sh
ahw scan Saltline/receiver-drift Saltline/evidence/r.db
ahw export Saltline/evidence/r.db Saltline/evidence/r.json
ahw compare Saltline/evidence/s.json Saltline/evidence/r.json Saltline/evidence/r.receipt.json
```

本例故意拒收，退出码为 **1**，回执仍然有效。接收端可用下载的独立脚本从实盘重算（下面的 pin 仅适用于这个合成样例）：

```sh
python verify_handoff.py Saltline/evidence/s.json Saltline/receiver-drift --receipt Saltline/evidence/r.receipt.json --policy exact --pin a796d476c7c508af08ea0e99b8cb7849e86dc9580403548b5170e6a3fcf64b88
```

* `ahw summary 清单.json` 可离线校验清单并汇总内容摘要、文件数、总字节数及扩展名计数；不读取档案目录。
* 默认 `exact`：缺失、改动、多出任意一项均拒收。`allow-extra` 只允许额外文件，差异仍完整列出。
* 第二次交付请使用新的数据库、清单与回执文件名。`ahw audit` 从两份已保存的清单重算回执；独立脚本从接收盘重读字节。复核两份回执后，`ahw rounds 旧回执 新回执` 列出已清除、新引入和持续存在的路径差异。
* 比对与复核退出码：**0 通过，1 有效拒收，2 无法作出有效判定**。任务暂停不是验收结论。中断可从上个完整文件继续，当前未完成文件从头读。初次目录枚举尚未提交时，请用新的任务文件重建。
* 输出与工作目录放在两端档案之外；不覆盖已有清单或回执。不提供自动复制、删除、同步、恢复原件等功能。

## 适用边界与可复现性

仅校验普通文件路径和内容，不证明作者身份、移交时间、ACL、扩展属性或空目录完整性。符号链接、重解析点、特殊文件、歧义名称及读盘错误会阻止封存。应暂停写入或使用只读快照；用户态扫描不能提供文件系统的原子快照。SQLite、含绝对路径的工作区和真实档案不应公开，清单的相对路径也可能含敏感信息。

本项目的 JSON 是工作台证据格式，不是新归档标准，不声明 BagIt 兼容。请见[成熟方案调研](docs/prior-art.md)、[实际 BagIt 对照实验](docs/bagit-check.md)、[架构与限制](docs/architecture.md)、[字节级格式](docs/evidence-format.md)及[可复核样例](examples/evidence/)。

```sh
python -m pip install build==1.2.2.post1 setuptools==75.8.0 wheel==0.45.1
python tools/build_wheel.py --out dist
python -m pip install --no-index --find-links dist archive-handoff-workbench
python -m unittest discover -s tests -v

# 可选开发检查（pytest 与 Ruff）
python -m pip install -e ".[dev]"
ruff check .
pytest -q
```

构建脚本在两个干净目录中分别构建，逐字节比较 wheel；[CI](https://github.com/Master-626/archive-handoff-workbench/actions/workflows/ci.yml) 覆盖 Linux、Windows、macOS。[MIT 许可](LICENSE)。代码与合成材料为本项目制作，开发中使用了 AI 辅助；截图和无声视频均来自真实运行。

