# BeliefFlow 非 Oracle 门锚点重构提案

日期：2026-04-15  
面向对象：Codex / 后续实现者  
背景来源：基于当前 failure note、benchmark 现象、状态设计描述的架构级提案，而不是逐行代码审查。

---

## 1. 问题背景

当前 BeliefFlow large 场景在移除若干 oracle-like / ToS-specific shortcut 之后，暴露出了更本质的问题：

- 本地 doorway probing 已经不再是主要瓶颈。
- 真正的主问题是：**在非 oracle 观测条件下，门的观测、房间侧锚点、结构性门实例被混在了一起**。
- 次要问题是：**50-step budget 下的房间完成策略仍然偏弱**。

当前运行时必须遵守的硬约束：

### 允许依赖的运行时信息

- 解析后的 observation
- 当前 agent pose / room id
- action success / failure
- action 之后真实发生的 room change
- 当前 episode 的局部历史

### 禁止作为在线真值依赖的内容

- `env mask`
- `env gates`
- `env rooms_by_gate`
- `env adjacent_rooms_by_room`
- `gate ori_by_room`

这些环境内部信息可以用于 offline evaluation 或 debug，但不能作为在线控制的真值来源。

---

## 2. 当前失败现象的本质

从失败 seed 的描述看，最核心的模式是：

- 系统在某个房间里看见了一个 gate
- 然后把这个 gate 过早地承诺为“这个房间的本地门锚点”
- 再进一步把它当作结构连接的一部分
- 最终控制器导航到一个**结构上不可能存在的本地门锚点**

这在 seed 1 / 5 / 17 上都出现了。

### 当前错误推理链可形式化为

```math
\text{gate visible in room } r
\Rightarrow \text{gate.room\_id} = r
\Rightarrow \text{room } r \text{ owns this door anchor}
\Rightarrow \text{controller may navigate via it}
```

但在非 oracle 条件下，上述推理不成立。因为至少有三种不同语义被混在了一起：

```math
\text{observed\_from\_room}
\neq
\text{anchor\_room}
\neq
\text{door endpoints}
```

也就是说：

1. **在哪个房间里看见门**，不等于  
2. **这个门锚点属于哪个房间的一侧**，也不等于  
3. **这扇门真实连接哪两个房间**。

---

## 3. 当前主诊断

### 3.1 `ObjectBelief.room_id` 不适合表达 gate

对普通对象，单个 `room_id` 足够。

对 gate，不够。因为 gate 至少涉及以下不同语义：

- `observed_from_room`
- `currently visible from this room`
- `reachable anchor from this room`
- `door structurally connects room A <-> room B`

把这些压缩到一个标量 `room_id` 中，会导致错误承诺。

### 3.2 gate observation 被过度承诺成 room-local structure

如果 `RuleMapUpdater` 仍然将所有 visible gate 直接写成：

```python
room_id = state.agent.room_id
```

那么这在普通 object 上是“局部观察记录”，但在 gate 上却会被后续逻辑误用成“结构声明”。

这正是 large seeds 中出现 impossible local anchor 的根因。

### 3.3 系统缺少明确的 room-local door anchor memory

系统真正需要的不是：

- “某个 gate object 的 `room_id = X`”

而是以下几类独立记忆：

- “我在 room X 里见过一个疑似门的观测候选”
- “在 room X 中有一个可重访、可接近、可尝试穿越的本地门锚点”
- “一次成功穿越把 room X 的某个锚点和另一个房间联系起来了”

### 3.4 door identity 与 door anchor 被混为一谈

在非 oracle 约束下，不应假设：

- “一次在某房间看到的绿色门”
- 就已经等于
- “一个 resolved 的结构门实例”

正确做法应是将下列层次分离：

1. 房间内的视觉候选
2. 本房间可接近的门锚点
3. 跨房间转移证据形成的结构门实例

### 3.5 budget-aware room completion 仍然存在次级问题

seed 2 显示，即使整体拓扑没有严重崩坏，系统仍可能因为：

- 过早离开房间
- 太晚进入最后关键房间
- 没有在低预算阶段优先覆盖剩余高价值不确定性

而造成 96% 节点覆盖但仍漏一个对象。

---

## 4. 设计原则

本提案的总原则只有一句：

```math
\text{Only transition evidence creates topology.}
```

也就是：

- 视觉观测不能直接创建拓扑边
- 视觉观测不能直接声明 door identity
- 只有**成功 room change 的证据**才能创建 confirmed adjacency

为了落实这个原则，建议把当前“门”相关记忆从单一对象表示拆成**三层半**：

1. 普通对象层：`ObjectBelief`
2. 门观测候选层：`GateCandidate`
3. 房间局部门锚点层：`DoorAnchor`
4. 结构门实例层：`DoorInstance`

这里之所以说是“三层半”，是因为 `GateCandidate` 是在视觉观测和门锚点之间的一层缓冲层，用于延迟承诺。

---

## 5. 建议的状态模型

## 5.1 普通对象层：保留 `ObjectBelief`

普通对象可以继续沿用现有对象建图思路。

```python
@dataclass
class ObjectBelief:
    object_id: str
    category: str
    room_id: int | None
    pose: Pose2D | None
    confidence: float
    last_seen_step: int
```

这里 `room_id` 仍然有意义，因为普通对象通常不涉及跨房间双侧结构绑定。

---

## 5.2 门观测候选层：新增 `GateCandidate`

`GateCandidate` 表示“我在某个房间里，从某个视角，看见过一个像门的东西”。

它不是门锚点，也不是结构门实例。

```python
@dataclass
class GateCandidate:
    candidate_id: str
    observed_from_room: int
    pose_estimate: Pose2D | None
    heading_estimate: float | None
    label_posterior: dict[str, float]
    seen_count: int
    last_seen_step: int
    status: Literal["raw", "pending_probe", "stale", "dead"]
    source_observation_ids: list[str]
```

### 关键语义

- `observed_from_room` 仅表示：**看到它时 agent 在哪个房间**。
- 它**不代表**这个门属于该房间的一侧。
- 它更**不代表**结构边已知。

因此：

```math
\text{GateCandidate} \not\Rightarrow \text{DoorAnchor}
```

---

## 5.3 房间局部门锚点层：新增 `DoorAnchor`

只有当某个 candidate 被局部动作证实“本房间可接近 / 可重访 / 可尝试穿越”时，才升格成 `DoorAnchor`。

```python
@dataclass
class DoorAnchor:
    anchor_id: str
    room_id: int
    reacquire_pose: Pose2D | None
    reacquire_radius: float
    heading_estimate: float | None
    label_posterior: dict[str, float]
    state: Literal[
        "verified_local",
        "crossed",
        "stale_crossed",
        "blocked",
        "contradictory",
    ]
    probe_attempts: int
    failed_probes: int
    successful_crossings: int
    target_room_counts: dict[int, int]
    linked_door_id: str | None
    source_candidate_ids: list[str]
```

### 这里的 `room_id` 才是正确的本地锚点语义

也就是说：

- `GateCandidate.observed_from_room` 只是观测发生地点
- `DoorAnchor.room_id` 才表示“这个锚点属于哪个房间的一侧”

因此：

```math
\text{observed\_from\_room} \neq \text{anchor\_room}
```

必须被状态层显式表示出来。

---

## 5.4 结构门实例层：新增 `DoorInstance`

真正的结构门实例只能由跨房间转移证据产生。

```python
@dataclass
class DoorInstance:
    door_id: str
    anchor_a: str
    room_a: int
    anchor_b: str | None
    room_b: int | None
    label_posterior: dict[str, float]
    status: Literal["one_sided", "resolved", "contradictory"]
    crossing_count: int
```

### 房间图 confirmed edge 的定义

```math
E_{confirmed} =
\{(r_i, r_j) \mid \exists \text{ successful crossing } r_i \rightarrow r_j\}
```

即：

- 只有一次实际成功的 room change 才允许向 confirmed 拓扑图加入边。

因此：

```math
\text{DoorAnchor} \not\Rightarrow \text{DoorInstance}
```

只有穿越证据才能把 anchor 推进到 door instance 层。

---

## 6. 关键不变量

建议将以下三条作为架构级不变量，并写入测试。

### 不变量 1

```math
\text{GateCandidate} \not\Rightarrow \text{DoorAnchor}
```

看见门，不代表已经拥有本房间锚点。

### 不变量 2

```math
\text{DoorAnchor} \not\Rightarrow \text{DoorInstance}
```

一个可接近的门口，不代表已知结构连接。

### 不变量 3

```math
\text{DoorInstance edge} \Rightarrow \text{successful crossing history}
```

任何 confirmed 拓扑边都必须能追溯到成功跨房间的历史证据。

这三条一旦成立，seed 1 / 5 / 17 中那种“房间持有不可能存在的绿色本地门锚点”的问题会被根本性约束住。

---

## 7. 门候选与门锚点的关联规则

## 7.1 gate sighting 的正确表示

gate sighting 不应再落到 `ObjectBelief(room_id=agent.room_id)` 的结构语义中。

更合适的表示是：

```math
s_t = (\text{observed\_from\_room}, \hat p, \hat \theta, \text{label posterior}, t)
```

也就是一个房间内的视觉候选观测。

---

## 7.2 `DoorAnchor` 的 key 不应使用 `(label, observed_from_room)`

不建议用：

```python
(label, observed_from_room)
```

作为锚点 identity key。因为：

- `label` 只是感知证据，不是结构身份
- 同 label 可能在不同空间位置出现
- 仅凭 room + label 仍然容易把可见但不属于本房间侧的门错误吸附进来

更合理的 key / clustering 依据应该是：

```math
(\text{room\_id}, \text{spatial cluster}, \text{approach heading})
```

即：

1. 本房间 id
2. 房间坐标系中的空间簇
3. 接近方向 / 门法向近似

`label` 应只作为后验信息保存在 `label_posterior` 中，不作为 identity 的主键。

---

## 7.3 merge / split 的保守策略

### 同房间内合并条件

同房间内某个新 sighting `s` 可以与已有 anchor `a` 合并，当且仅当：

```math
\text{merge}(s, a) =
[r_s = r_a]
\land
[d(\hat p_s, \mu_a) < \tau_p]
\land
[|\Delta \theta| < \tau_\theta]
\land
[\text{no transition contradiction}]
```

也就是：

- 同房间
- 位置足够近
- 接近方向足够一致
- 没有与既有跨房间证据冲突

### 必须 split 或拒绝 merge 的情形

当出现以下任一情况时，应宁可拆开，也不要误合并：

- 同 label 但空间位置呈现明显双峰
- 同候选经多次 probe 后到达了互斥的目标房间
- 候选靠近的是不同 entry side
- 已有 anchor 的 target-room 证据与新证据冲突

这里推荐明确偏向：

```math
\text{cost(false merge)} \gg \text{cost(false split)}
```

因为 false merge 会污染拓扑图并导致导航灾难；false split 一般只会多探一次门，代价更小。

### 跨房间绝不依据 label 合并

- 不允许因为两个房间中都看到了“green door”，就直接推定它们是同一个结构门。
- 跨房间绑定必须依赖成功转移证据。

---

## 8. 控制器行为重构

建议在现有 FSM 基础上，将门相关行为改为以 `DoorAnchor` 为中心，而不是以 generic gate object 为中心。

## 8.1 推荐的 macro states

建议至少存在如下控制状态：

- `complete_room`
- `select_frontier`
- `navigate_to_anchor`
- `reacquire_anchor`
- `probe_anchor`
- `resolve_transition`
- `replan`

---

## 8.2 `navigate_to_room` 不应再导航到 gate object

当只持有一个 stale local anchor，而当前 FOV 中没有该门时，不应尝试“导航到门对象”。

应改为两段式：

### 第一段：导航到目标房间

高层路径规划只在 confirmed room graph 上进行，不使用视觉候选直接造边。

### 第二段：导航到锚点的重访区域

进入目标房间后，去 `anchor.reacquire_pose` 附近进行重访。

可形式化表示为：

```math
\text{target zone}(a) = (\mu_a, r_a, \theta_a)
```

控制器在该区域执行 `reacquire_anchor`：

1. 旋转扫描
2. 小幅 lateral probe
3. 如果重新看到与该 anchor 一致的门候选，则进入 `probe_anchor`
4. 如果仍找不到，则降低该 anchor 置信度并重新规划

### 关键点

stale anchor 的语义应是：

- “重访一个房间中的局部地点”

而不是：

- “相信某个历史上见过的门对象一定仍在当前 FOV 中”

---

## 8.3 `probe_anchor`：保留现有 action-based probing 的优点

你已经验证过：

- doorway traversal 使用 action-based probe sequence
- pending doorway probes 保持活跃

这部分思路是对的，不必推倒重来。

但输入目标应从“gate object”切换为“anchor / candidate”，并且 probe 结束后更新的是：

- anchor 状态
- crossing history
- door instance 证据

而不是直接修改 generic object 的 `room_id`。

---

## 8.4 `resolve_transition`：成功 room change 才产生结构证据

一旦发生真实 room change：

```math
(r_{prev}, a) \xrightarrow{cross} r_{new}
```

应立即做以下更新：

1. 记录 `anchor a` 从 `room_prev` 成功通向 `room_new`
2. 创建或更新一个 `DoorInstance(status="one_sided")`
3. 写入一个短期 `PendingArrivalBinding`

建议新增：

```python
@dataclass
class PendingArrivalBinding:
    from_anchor_id: str
    from_room: int
    to_room: int
    entry_pose: Pose2D
    created_step: int
    expires_step: int
```

这表示：

- “我刚刚从某个旧房间锚点穿过门进入了新房间，接下来几步是绑定新房间对侧锚点的最佳窗口”。

---

## 8.5 进入新房间后的对侧锚点绑定

刚过门后的几步，应优先执行一个简短的 look-back / near-entry reacquire 程序：

1. 小角度转身
2. 检查 entry side 附近是否存在门候选
3. 若存在，则升格为当前房间的 `DoorAnchor`
4. 与刚刚的 one-sided `DoorInstance` 进行绑定

如果未找到也没关系：

- `DoorInstance` 先保持 `one_sided`
- 等未来再次从该房间靠近 entry side 时再补绑定

这能避免强行立即完成双侧解析而导致误绑定。

---

## 8.6 控制器如何避免 invent impossible room-local anchors

控制器只能将以下状态的 anchor 视为可导航拓扑元素：

```math
\text{navigable\_anchors}(r)
=
\{a \mid a.room_id=r,\; a.state \in
\{\text{verified\_local},\text{crossed},\text{stale\_crossed}\}\}
```

以下对象不得直接进入高层 room planning：

- raw gate sighting
- `GateCandidate(status="raw")`
- 任何尚未被局部动作证实的视觉门候选
- generic gate object

这一条是 seed 1 / 5 / 17 的直接防线。

---

## 9. 对 `state.py` / `map_updater.py` / `controller.py` 的具体建议

## 9.1 `src/beliefflow/core/state.py`

建议新增以下状态容器：

```python
gate_candidates_by_room: dict[int, list[GateCandidate]]
door_anchors_by_room: dict[int, list[str]]
door_anchors: dict[str, DoorAnchor]
door_instances: dict[str, DoorInstance]
pending_arrival_binding: PendingArrivalBinding | None
```

### 重要约束

- gate 不再依赖 `ObjectBelief.room_id` 承担结构语义
- 即使为了 debug 仍保留 gate object，也不能再让 controller 用它做房间图推理

---

## 9.2 `src/beliefflow/rules/map_updater.py`

### 对普通对象

保留当前逻辑：

- 更新 `ObjectBelief`
- 可写 `room_id = state.agent.room_id`

### 对 gate / doorway 观测

改成仅做以下事情：

1. 生成原始 gate observation
2. 关联到当前房间下的某个 `GateCandidate`
3. 更新 candidate 的 `pose_estimate`、`heading_estimate`、`label_posterior`
4. 不更新 room adjacency
5. 不创建结构 door ownership
6. 不生成高层可导航边

一句话概括：

- `map_updater` 对 gate 只负责 **perception memory**
- 不负责 **topology truth**

---

## 9.3 `src/beliefflow/fsm/controller.py`

建议替换三类行为来源。

### 1. room <-> door memory 的来源

从：

- gate observation 直接生成

改为：

- `DoorAnchor`
- `successful crossing history`
- `DoorInstance`

### 2. navigation target 的来源

从：

- gate object / door object

改为：

- `anchor_id`
- `anchor.reacquire_pose`
- `anchor.reacquire_radius`

### 3. room graph update 的来源

从：

- 看见门就推断 room adjacency

改为：

- 成功跨房间才确认 edge

---

## 10. 推荐的伪代码流程

## 10.1 gate observation 更新

```python
def update_gate_observations(obs, state):
    room_id = state.agent.room_id
    for gate_obs in parse_gate_observations(obs):
        cand = associate_or_create_candidate(
            room_id=room_id,
            pose=gate_obs.pose,
            heading=gate_obs.heading,
            label=gate_obs.label,
            state=state,
        )
        cand.seen_count += 1
        cand.last_seen_step = state.step
        cand.pose_estimate = fuse_pose(cand.pose_estimate, gate_obs.pose)
        cand.heading_estimate = fuse_heading(cand.heading_estimate, gate_obs.heading)
        cand.label_posterior = update_label_posterior(cand.label_posterior, gate_obs.label)
        if cand.status == "raw":
            cand.status = "pending_probe"
```

注意：这里不创建 room edge，不写 gate `room_id` 作为结构真值。

---

## 10.2 candidate 升格为 anchor

```python
def maybe_promote_candidate_to_anchor(candidate, local_probe_result, state):
    if not local_probe_result.reachable_from_current_room:
        return None
    if not local_probe_result.reacquire_pose:
        return None

    anchor = create_or_merge_anchor(
        room_id=state.agent.room_id,
        pose=local_probe_result.reacquire_pose,
        heading=local_probe_result.heading_estimate,
        label_posterior=candidate.label_posterior,
        source_candidate_id=candidate.candidate_id,
        state=state,
    )
    anchor.state = "verified_local"
    return anchor
```

升格条件的关键是：

- 不是“看到了门”
- 而是“通过局部动作证实它是本房间内一个可接近 / 可重访的门口位置”

---

## 10.3 成功穿越后的结构更新

```python
def on_successful_room_change(prev_room, prev_anchor_id, new_room, state):
    anchor = state.door_anchors[prev_anchor_id]
    anchor.successful_crossings += 1
    anchor.target_room_counts[new_room] = anchor.target_room_counts.get(new_room, 0) + 1
    anchor.state = "crossed"

    door = get_or_create_one_sided_door_instance(
        from_anchor_id=prev_anchor_id,
        from_room=prev_room,
        to_room=new_room,
        state=state,
    )
    door.crossing_count += 1

    add_confirmed_room_edge(prev_room, new_room, state)

    state.pending_arrival_binding = PendingArrivalBinding(
        from_anchor_id=prev_anchor_id,
        from_room=prev_room,
        to_room=new_room,
        entry_pose=state.agent.pose,
        created_step=state.step,
        expires_step=state.step + ARRIVAL_BINDING_TTL,
    )
```

这里必须强调：

- `add_confirmed_room_edge` 只能在真实 room change 之后调用。

---

## 10.4 新房间入口侧对侧锚点绑定

```python
def resolve_arrival_binding(obs, state):
    pab = state.pending_arrival_binding
    if pab is None or state.step > pab.expires_step:
        return

    candidate = find_entry_side_candidate_near_pose(
        room_id=state.agent.room_id,
        entry_pose=pab.entry_pose,
        observations=obs,
        state=state,
    )
    if candidate is None:
        return

    anchor_b = promote_or_merge_arrival_anchor(candidate, state)
    if anchor_b is None:
        return

    bind_opposite_anchor(
        from_anchor_id=pab.from_anchor_id,
        to_anchor_id=anchor_b.anchor_id,
        from_room=pab.from_room,
        to_room=pab.to_room,
        state=state,
    )
    state.pending_arrival_binding = None
```

这一步能让 door instance 逐步从 `one_sided` 变成 `resolved`。

---

## 11. Budget-aware room completion 的建议

这部分主要针对 seed 2。

## 11.1 基本思路

对每个宏动作 `u` 赋予一个简单效用：

```math
J(u)=
\frac{
\mathbb E[\Delta \text{node}(u)]
+ \lambda \mathbb E[\Delta \text{edge}(u)]
+ \eta \mathbb E[\Delta \text{anchor-resolve}(u)]
}{
\mathbb E[\text{steps}(u)] + \epsilon
}
```

同时为每个房间定义一个 completion deficit：

```math
D(r)=w_o U_o(r)+w_s U_s(r)+w_a U_a(r)
```

其中：

- `U_o(r)`：对象未完成度
- `U_s(r)`：扫描覆盖未完成度
- `U_a(r)`：该房间未处理 door frontier 的未完成度

---

## 11.2 一个更实用的启发式版本

如果不想先上完整 utility 估计，可以先采用简单规则：

### 当 `budget_remaining > 15`

- 正常探索
- 可以开放新的 anchor probe
- 允许继续解析未决门前沿

### 当 `8 < budget_remaining <= 15`

- 对“纯探索型门探测”施加虚拟步数惩罚
- 优先访问高 deficit 房间
- 降低新 frontier 的开启倾向

### 当 `budget_remaining <= 8`

- 除非某 anchor 是到达最高 deficit 房间的必要路径，否则禁止新的 exploratory probe
- 进入目标房间后，优先进行 deterministic room sweep
- 避免在最后阶段因为追新门而漏掉已知高价值房间内未发现对象

这类规则对 seed 2 很可能会直接有帮助。

---

## 12. 实施顺序建议

为了控制重构风险，建议分三阶段做。

## 阶段 1：最小正确修复

目标：先切断“视觉门 -> 结构门”的错误通路。

### 具体动作

1. gate 不再进入 `ObjectBelief.room_id` 的结构语义
2. 增加 `GateCandidate`
3. room graph 只由成功 crossing 更新
4. controller 不再导航到 generic gate object，而是导航到 candidate / anchor 的重访点

### 预期收益

这一步最可能优先修复 seed 1 / 5 / 17。

---

## 阶段 2：将 `DoorAnchor` 与 `DoorInstance` 做实

目标：提高门记忆的稳定性与重访能力。

### 具体动作

1. 增加 `DoorAnchor`
2. 实现 `reacquire_anchor`
3. 实现 `probe_anchor`
4. 增加 `PendingArrivalBinding`
5. 引入 `DoorInstance(status="one_sided" -> "resolved")`

### 预期收益

- 减少“到了房间但找不到历史那扇门”的问题
- 支持更稳的局部控制与后续房间图修正

---

## 阶段 3：处理低预算末期覆盖不足

目标：改善 seed 2 这类次级问题。

### 具体动作

1. 引入 room deficit
2. 给宏动作加 utility / score
3. 在 late-budget 阶段禁止不必要的新 frontier probe
4. 强化最后若干步的房间完成优先级

---

## 13. 回归测试建议

建议至少增加以下测试。

### 13.1 结构不变量测试

- `test_gate_sighting_does_not_create_room_edge`
- `test_gate_sighting_does_not_create_verified_local_anchor`
- `test_successful_crossing_creates_one_sided_door_instance`

### 13.2 导航语义测试

- `test_navigate_to_room_uses_anchor_reacquire_pose_not_gate_object`
- `test_reacquire_anchor_fails_softly_and_replans`
- `test_arrival_binding_can_resolve_opposite_anchor`

### 13.3 数据关联测试

- `test_false_merge_prefers_split_under_conflict`
- `test_same_room_same_cluster_merges_candidate_into_anchor`
- `test_cross_room_same_label_does_not_merge_without_transition_evidence`

### 13.4 预算策略测试

- `test_low_budget_prefers_high_deficit_room_completion`
- `test_low_budget_avoids_new_exploratory_probe`

其中最关键的是前三条结构不变量测试，它们就是防止 seed 1 / 5 / 17 类错误回归的护城河。

---

## 14. 对当前失败 seed 的预期影响

## 14.1 seed 1 / 5 / 17

这三个 seed 的共同病灶是：

```math
\text{visual sighting}
\rightarrow
\text{false local anchor}
\rightarrow
\text{wrong room graph / wrong nav target}
```

因此，只要将：

- 视觉候选
- 本地锚点
- 结构实例

彻底分层，并禁止“仅凭看见门创建结构边”，这些 seed 应该优先出现明显改善。

---

## 14.2 seed 2

这个 seed 不一定会因 ontology 重构自动完全修复。

它更可能是：

- 房间完成策略不够强
- 预算末期缺少对剩余高价值不确定性的优先级控制

因此更需要第 11 节中的 budget-aware room completion 策略来补。

---

## 15. 推荐的实现准则

### 准则 1：观测不是结构

- `GateCandidate` 只表示“看见过”
- `DoorAnchor` 才表示“本房间可接近的门侧”
- `DoorInstance` 才表示“结构门连接”

### 准则 2：拓扑只能由转移证据创建

- 所有 confirmed room edge 必须可追溯到成功 room change 历史

### 准则 3：宁可 false split，也不要 false merge

- 门误合并的代价远大于门误拆分

### 准则 4：导航目标应是 anchor，而不是 generic gate object

- 导航应面向可重访的局部控制点，而不是脆弱的视觉对象实例

### 准则 5：晚期预算下优先补高 deficit 房间

- 不要在最后几步仍频繁为新 frontier 付出探索成本

---

## 16. 给 Codex 的直接实现任务清单

可直接将下面内容作为修改任务。

### Task A：状态层重构

1. 在 `src/beliefflow/core/state.py` 中新增：
   - `GateCandidate`
   - `DoorAnchor`
   - `DoorInstance`
   - `PendingArrivalBinding`
2. 在全局状态中增加：
   - `gate_candidates_by_room`
   - `door_anchors_by_room`
   - `door_anchors`
   - `door_instances`
   - `pending_arrival_binding`
3. 确保 gate 不再通过 `ObjectBelief.room_id` 承担结构门语义

### Task B：感知更新重构

1. 修改 `src/beliefflow/rules/map_updater.py`
2. 对普通对象保留现有更新逻辑
3. 对 gate/doorway 观测改为：
   - 更新 / 创建 `GateCandidate`
   - 不创建 room adjacency
   - 不把 visible gate 直接变成 structure truth

### Task C：控制器重构

1. 修改 `src/beliefflow/fsm/controller.py`
2. 将门相关导航目标从 generic gate object 改为 `DoorAnchor`
3. 增加以下状态或等价逻辑：
   - `navigate_to_anchor`
   - `reacquire_anchor`
   - `probe_anchor`
   - `resolve_transition`
4. 仅在成功 room change 后更新 confirmed room graph
5. 增加 `PendingArrivalBinding` 处理逻辑，用于过门后的对侧锚点解析

### Task D：预算策略增强

1. 为房间维护 completion deficit 分数
2. 在 late-budget 阶段减少新 frontier probe
3. 提高高 deficit 房间的完成优先级

### Task E：测试补充

1. 添加结构不变量测试
2. 添加 candidate / anchor / door instance 的数据关联测试
3. 添加 late-budget completion 策略测试

---

## 17. 最终结论

当前 BeliefFlow 的关键问题，不再是“如何把门探过去”，而是：

- **如何在非 oracle 观测条件下，正确表示门的观测、锚点与结构连接之间的层次关系**。

因此下一步最值得做的，不是继续微调 local doorway probing，而是：

### 核心重构方向

- 保留 `ObjectBelief` 用于普通对象
- 停止把 gate 当作普通对象承载结构记忆
- 新增 `GateCandidate` 表示视觉候选
- 新增 `DoorAnchor` 表示房间局部门锚点
- 新增 `DoorInstance` 表示结构连接
- 让导航目标指向 anchor，而不是 gate object
- 让拓扑边只从成功穿越证据中产生

最重要的一句话是：

```math
\text{Only transition evidence creates topology.}
```

如果这个原则被系统性落实，seed 1 / 5 / 17 这类“结构上不可能的本地门锚点”问题，大概率会首先被修掉；seed 2 则需要再叠加 budget-aware room completion 才能进一步改善。

