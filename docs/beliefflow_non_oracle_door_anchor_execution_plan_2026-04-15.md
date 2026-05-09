# BeliefFlow 非 Oracle 门锚点执行版计划

日期：2026-04-15  
状态：执行版  
用途：作为接下来逐步改代码的唯一主计划

---

## 1. 目标

把 BeliefFlow 当前的 large failure，从“靠 ToS-specific shortcut 暂时打穿”切换到“在非 oracle 约束下稳定成立”的架构。

这里的核心不是继续调 prompt，而是把门相关记忆与控制逻辑改对：

- 视觉门观测不再直接变成结构真值
- room-local door anchor 与 structural door instance 分层
- confirmed room graph 只由成功 crossing 产生
- controller 导航目标从 generic gate object 改为 anchor / reacquire zone

---

## 2. 当前结论

当前最关键的两份分析文档：

- [non_oracle_large_failure_analysis_20260415.md](/C:/project/my_data/beliefflow/docs/non_oracle_large_failure_analysis_20260415.md)
- [beliefflow_non_oracle_door_anchor_redesign_2026-04-15.md](/C:/project/my_data/beliefflow/docs/beliefflow_non_oracle_door_anchor_redesign_2026-04-15.md)

当前 benchmark 现实：

- targeted fix 已经能打穿 `large seed=3/11`
- 但在更严格的非作弊 harness 下，`large seed=1/2/5/17` 仍然失败
- 代表性结果见：
  - [phase2_20260414_235919.md](/C:/project/my_data/beliefflow/benchmarks/phase2_20260414_235919.md)
  - [phase2_20260415_000737.md](/C:/project/my_data/beliefflow/benchmarks/phase2_20260415_000737.md)
  - [phase2_20260415_004329.md](/C:/project/my_data/beliefflow/benchmarks/phase2_20260415_004329.md)

当前测试状态：

- `39 passed`

---

## 3. 硬约束

运行时允许依赖：

- 解析后的 observation
- 当前 agent pose / room id
- action success / failure
- action 后真实发生的 room change
- 当前 episode 局部历史

运行时禁止依赖为在线真值：

- `env mask`
- `env gates`
- `env rooms_by_gate`
- `env adjacent_rooms_by_room`
- `gate ori_by_room`

这些内容可以用于：

- offline evaluation
- debugging
- regression analysis

但不能进入在线控制闭环。

---

## 4. 必须锁死的设计原则

### 原则 1：观测不是拓扑

看见门，不等于知道门连接哪两个 room。

### 原则 2：只有 transition evidence 才能创建 confirmed topology

唯一允许创建 confirmed room edge 的证据是：

- 成功 crossing
- 并且 action 后真实发生 room change

### 原则 3：generic gate object 不再承载结构语义

gate object 可以保留用于：

- 当前 FOV 展示
- planner/action 可见目标
- debug trace

但不能再作为：

- room graph 更新来源
- confirmed door identity 来源
- stable navigation memory 来源

### 原则 4：controller 导航 anchor，不导航 generic gate object

当门不在当前 FOV 中时，controller 不能再假设：

- “历史上见过的 gate object 仍然是一个有效目标”

controller 应导航到：

- room-local anchor 的 reacquire zone

### 原则 5：宁可 false split，也不要 false merge

门误合并会污染拓扑并导致灾难性导航错误。  
门误拆分最多导致额外 probe，一般代价更小。

---

## 5. 统一后的问题定义

当前主问题不是 doorway probe 本身，而是 **门的三层语义仍然混在一起**：

1. 视觉上看到一个像门的东西
2. 在本 room 内存在一个可重访、可接近、可尝试穿越的门侧锚点
3. 存在一个真实连接两个 room 的结构门实例

当前实现里，这三层被不同程度地压进了：

- `ObjectBelief(room_id)`
- `door_hypotheses`
- `door_instances`

所以 large 失败的根因是：

- gate observation 被过早承诺成 room-local anchor
- room-local anchor 又被过早承诺成 structural door instance

次级问题是：

- 在 50-step budget 下，room completion / 退出策略不够强

---

## 6. 执行策略

不一次性全量重构。  
按五个阶段推进，每一阶段都必须满足：

1. 有清晰的状态边界
2. 有可运行测试
3. 有可比较 benchmark

---

## 7. 阶段 0：冻结基线与不变量

### 目的

先把“什么算作弊、什么算正确结构行为”写成测试护栏，避免后续反复回退。

### 要做的事

1. 明确 gate 相关结构不变量测试
2. 把当前 non-oracle 约束写死到测试和文档里
3. 固定当前 benchmark 参考文件

### 新增 / 强化的测试

- `test_gate_sighting_does_not_create_confirmed_room_edge`
- `test_gate_sighting_does_not_create_structural_door_instance`
- `test_gate_object_room_id_is_not_used_as_topology_truth`
- `test_successful_room_change_is_required_for_confirmed_edge`

### 主要文件

- `tests/test_gate_navigation_runtime.py`
- `tests/test_controller_navigation_scaffolding.py`
- `docs/*.md`

### 验收标准

- 回归测试全绿
- 未来任何重新引入 `mask/gates` 在线真值的改动都会打红至少一个测试

---

## 8. 阶段 1：引入 GateCandidate，切断 gate observation -> structure

### 目的

把 gate 感知记忆从结构记忆里拆出来。

### 设计决定

gate 相关数据拆成：

- `ObjectBelief`
  - 仅作当前可见对象 / debug / trace
- `GateCandidate`
  - 表示“在某 room 里看见过一个像门的东西”

此阶段还不引入完整 `DoorAnchor` 控制逻辑，只先把 perception memory 独立出来。

### 最小数据结构

建议先加：

```python
class GateCandidate(BaseModel):
    candidate_id: str
    observed_from_room: int
    position_estimate: Optional[list[int]]
    heading_estimate: Optional[str]
    label_posterior: dict[str, float]
    seen_count: int
    last_seen_step: int
    status: Literal["raw", "pending_probe", "stale", "dead"]
```

### 要做的事

1. `state.py` 增加 `GateCandidate`
2. `SharedState` 增加：
   - `gate_candidates`
   - `gate_candidates_by_room`
3. `map_updater.py` 对 gate：
   - 更新 / 创建 `GateCandidate`
   - 不更新任何 room adjacency
   - 不生成任何 confirmed door identity
4. `controller.py` 停止从 generic gate object 直接生成结构门记忆

### 主要文件

- `src/beliefflow/core/state.py`
- `src/beliefflow/rules/map_updater.py`
- `src/beliefflow/fsm/controller.py`
- tests

### 验收标准

- gate observation 仍可被 planner/action 看见
- 但仅凭 gate observation，不会新增 confirmed room edge 或 structural door instance

---

## 9. 阶段 2：引入 DoorAnchor 最小版本

### 目的

让 controller 有一个明确的 room-local 可重访目标，而不是继续依赖 stale gate object。

### 设计决定

`DoorAnchor` 的语义是：

- 本 room 内一个经过局部动作证实可接近 / 可重访 / 可尝试 probe 的门侧

不是：

- generic gate object
- 也不是 confirmed structural door instance

### 最小数据结构

```python
class DoorAnchor(BaseModel):
    anchor_id: str
    room_id: int
    reacquire_position: Optional[list[int]]
    reacquire_radius: float = 2.0
    heading_estimate: Optional[str]
    label_posterior: dict[str, float]
    state: Literal["verified_local", "crossed", "blocked", "stale"]
    probe_attempts: int = 0
    failed_probes: int = 0
    linked_door_id: Optional[str] = None
    source_candidate_ids: list[str] = Field(default_factory=list)
```

### 要做的事

1. 增加 `DoorAnchor`
2. 定义 candidate -> anchor 的最小升格条件
   - 必须经过局部动作证实其可重访 / 可接近
   - 不能仅因“看见了门”
3. controller 增加：
   - `select_anchor`
   - `navigate_to_anchor`
   - `reacquire_anchor`
4. 让导航目标改为：
   - anchor 的 reacquire zone
   - 而不是 generic gate object

### 主要文件

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`
- 可能需要更新 `schemas.py` 的 planner input 展示字段

### 验收标准

- 当门不在当前 FOV 中时，controller 仍可基于 anchor 进行回访
- 不再出现“历史 gate object 直接当导航终点”的逻辑

---

## 10. 阶段 3：DoorInstance 与 confirmed room graph 只从 crossing 产生

### 目的

把结构拓扑完全建立在 transition evidence 上。

### 设计决定

confirmed room graph 的边定义：

- 只有成功 crossing 且 room change 发生后，才允许创建

此阶段引入：

- `DoorInstance`
- `PendingArrivalBinding`

### 最小数据结构

```python
class DoorInstance(BaseModel):
    door_id: str
    anchor_a_id: str
    room_a: int
    anchor_b_id: Optional[str] = None
    room_b: Optional[int] = None
    status: Literal["one_sided", "resolved", "contradictory"] = "one_sided"
    crossing_count: int = 0
```

```python
class PendingArrivalBinding(BaseModel):
    from_anchor_id: str
    from_room: int
    to_room: int
    entry_position: list[int]
    created_step: int
    expires_step: int
```

### 要做的事

1. crossing 成功后：
   - 更新 anchor crossing stats
   - 创建 / 更新 `DoorInstance(one_sided)`
   - 写 confirmed room edge
   - 创建 `PendingArrivalBinding`
2. 在新 room 入口侧短窗口内：
   - 尝试绑定对侧 anchor
   - 若成功则把 `DoorInstance` 升为 `resolved`
3. 所有 confirmed room graph 更新只走这条路径

### 主要文件

- `src/beliefflow/core/state.py`
- `src/beliefflow/fsm/controller.py`

### 验收标准

- 不再存在“看见门就有 confirmed edge”
- confirmed edge 一定能追溯到 crossing history

---

## 11. 阶段 4：把 controller 真正改成 anchor-driven

### 目的

把当前 `navigate_to_room` 中仍然残留的 generic gate object 依赖清掉。

### 目标控制流

```text
room_state
-> choose target room or target anchor
-> navigate to room if needed
-> reacquire anchor locally
-> probe anchor
-> resolve transition
-> update confirmed room graph
```

### 要做的事

1. `room_state` 中新增或等价支持：
   - `navigate_to_anchor`
   - `reacquire_anchor`
   - `probe_anchor`
   - `resolve_transition`
2. split planner 输入里减少对 generic gate object 的依赖
3. action planner 接收的是：
   - 当前 room-local anchor 目标
   - reacquire zone / probe mode

### 主要文件

- `src/beliefflow/fsm/controller.py`
- `src/beliefflow/core/schemas.py`
- `src/beliefflow/agents/action_planner_agent.py`
- `src/beliefflow/rules/action_planner.py`

### 验收标准

- 当前 large failure 不能再以“导航到不可能存在的本地绿色门锚点”形式出现

---

## 12. 阶段 5：补 budget-aware room completion

### 目的

解决像 `seed=2` 这类：

- 拓扑大体没崩
- 但 50-step 下最后漏 1 个对象

### 设计决定

先不上复杂 utility model，先做启发式版本。

### 启发式规则

当 `budget_remaining > 15`：

- 正常探索
- 允许新 anchor probe

当 `8 < budget_remaining <= 15`：

- 对新 frontier probe 加惩罚
- 优先高 deficit room

当 `budget_remaining <= 8`：

- 除非必须经过，否则禁止新的 exploratory probe
- 进入目标房间后优先 deterministic room sweep

### 主要文件

- `src/beliefflow/fsm/controller.py`
- 可能新增 `room deficit` 辅助逻辑

### 验收标准

- `seed=2` 这类“96% 但漏 1 个对象”现象显著下降

---

## 13. 代码改动顺序

真正执行时按这个顺序来，不并行乱改。

### Slice A

阶段 1 的最小状态结构与测试护栏：

- `GateCandidate`
- map updater gate path 改造
- 停止 gate observation 直接建结构边

### Slice B

阶段 2 的最小 anchor 模型：

- `DoorAnchor`
- candidate -> anchor 升格
- reacquire zone

### Slice C

阶段 3 的 one-sided `DoorInstance`：

- crossing -> confirmed edge
- pending arrival binding

### Slice D

阶段 4 的 controller 重接线：

- anchor-driven navigation

### Slice E

阶段 5 的 budget-aware completion

---

## 14. Benchmark 节点

每个阶段结束都跑，不要只看单测。

### 阶段 1 结束

- `small seed=42`
- `medium seed=42`
- `large seed=3,11`

目的：

- 确认没有把当前已修的 doorway probing regression 打坏

### 阶段 2-3 结束

- `large seed=1,5,17`

目的：

- 看 impossible local anchor 问题是否显著下降

### 阶段 4 结束

- `large seed=1,2,3,5,11,17`

目的：

- 形成新的 non-oracle large 主基线

### 阶段 5 结束

- 对 `large` 多 seed 再扩展一轮

---

## 15. 当前第一阶段的明确任务

接下来真正开始改代码时，先做下面这些，不跨阶段。

1. 在 `state.py` 增加 `GateCandidate`
2. 在 `SharedState` 增加 gate candidate 容器
3. 修改 `map_updater.py`
   - gate 进入 candidate memory
   - gate 不再承担结构 room 语义
4. 修改 `controller.py`
   - 停止从 generic gate object 直接生成结构门记忆
5. 补对应测试
6. 跑 `pytest`
7. 跑 `large seed=3,11`

只有这一步完成并稳定后，再进入 `DoorAnchor`

---

## 16. 暂不做的事

为了避免失控，以下内容先不做：

- 一次性引入完整 Bayesian overhaul
- 一次性重写全部 split planner prompt
- 同时做 UI / trace schema 大改
- 同时解决 edge coverage 优化
- 为所有 object 都重构状态层

当前目标很明确：

- 先把 non-oracle door semantics 做对

---

## 17. 最终判断

这份执行版计划的核心取舍是：

- 接受 `pro` 方案的大方向
- 但不一次性全量重构
- 先做最小正确分层
- 每一阶段都要求测试和 benchmark 共同通过

最重要的一句话不变：

```text
Only transition evidence creates topology.
```

后续所有实现都以这句为最高约束。
