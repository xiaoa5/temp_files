# Belief as Probability, Not Just Ranking

Date: 2026-04-15

## 1. Core Point

BeliefFlow currently uses several probability-like quantities:

- `room_belief`
- `gate_belief`
- `door_belief`
- gate candidate status such as `raw / pending_probe / stale`

But the runtime controller still mostly converts them into **hard ranking rules**.

Examples:
- `pending_probe > raw`
- "current navigation target stays active unless invalid"
- "pick the strongest known unresolved candidate"

That means the system often behaves greedily even though its memory is supposed to represent uncertainty.

The core mismatch is:

- **belief should represent uncertainty**
- but the controller often uses it as **discrete priority**

## 2. Why This Matters

If a belief is really a probability, the decision problem is not:

- "Which hypothesis currently looks best?"

It is:

- "Which action has the highest expected value under uncertainty?"

Those are different.

For example, between:
- an older `pending_probe` candidate
- a fresh `raw` candidate

the controller should not only ask:
- which one looks more confirmed

It should also ask:
- which one is more likely to reveal a new room
- which one carries more topology information
- which one is cheaper to test
- which one has already consumed budget without yielding progress

This is why purely greedy policies can be wrong even if the underlying belief numbers are reasonable.

## 3. Current Failure Pattern

Several recent large-seed failures fit this diagnosis.

### `seed=42`

The system eventually sees `green door` candidates, but does not follow through strongly enough.

This is not just a perception issue. It is a decision issue:
- the system has uncertainty over multiple door candidates
- but the controller still tends to collapse that uncertainty into local greedy moves around already-known doors

### `seed=5`

At one point room 2 contains:
- `green door` as older `pending_probe`
- `red door` as fresh `raw`

A naive greedy ranking can easily overcommit to the older candidate.

But if belief is treated probabilistically, a fresh raw candidate may still have higher expected topology gain, especially if testing it is cheap.

### `seed=13`

This one is now more local-probe specific, but even there the same issue appears:
- a remembered candidate exists
- repeated local attempts reduce its value
- but the system does not yet represent that reduction as a proper expected-value tradeoff

## 4. What the Controller Is Missing

The controller currently lacks an explicit notion of:

- expected structure gain
- retry cost
- exploration bonus
- candidate freshness bonus

Instead, these are approximated indirectly through:

- state labels
- cooldowns
- hand-written priority order

That works for many cases, but it is not yet a clean "decision under uncertainty" system.

## 5. Practical Consequence

The next stage of BeliefFlow should not be framed as:

- "make ranking smarter"

but rather as:

- "make action selection more consistent with probabilistic belief"

In practice this means:

1. Keep belief as a soft quantity.
2. Do not collapse it too early into hard status ordering.
3. Score candidate actions by expected value, not only by current status.

## 6. A Minimal Decision Template

For any candidate bridge or room-local search target, a future controller could score:

`decision_score = success_probability * structure_gain * information_gain - retry_cost`

Where:

- `success_probability`
  comes from current candidate belief / confidence

- `structure_gain`
  estimates how much new topology could be unlocked

- `information_gain`
  estimates how much uncertainty would be reduced even if the attempt fails

- `retry_cost`
  increases with repeated failed probes or long travel distance

This is still heuristic, but it is much closer to using belief as probability rather than as a fixed rank.

## 7. What Should Still Remain Harness-Owned

Even if BeliefFlow moves in this direction, some things should still remain deterministic harness responsibilities:

- invalid navigation cleanup
- room-state transitions
- bridge-room audit triggers
- anti-leak guards
- doorway transition confirmation

Expected-value control should guide which candidate or room is worth testing next.

It should not replace the harness boundary logic.

## 8. Suggested Interpretation for Future Work

The remaining problems should be divided like this:

- **Harness problems**
  - room completion too early
  - suspicious room audit missing
  - invalid room navigation
  - candidate leak through wrong resolved door

- **Probabilistic decision problems**
  - fresh raw vs older pending candidate
  - when to keep exploiting vs switch exploration
  - how long to persist on a weak candidate before lowering its value

This separation matters because not every remaining failure should be solved with more controller rules.

Some should be solved by making candidate choice more belief-consistent.

## 9. Bottom Line

BeliefFlow already stores uncertainty-like signals, but the controller still often acts as if they were hard priorities.

That is why "too greedy" keeps appearing as a failure pattern.

So the right direction is not:

- remove greediness entirely

It is:

- keep greediness as the default fast policy
- add probabilistic exploration pressure when uncertainty remains high

In short:

**If belief really means probability, then action choice should move from hard ranking toward expected-value control.**
