# 窄廊放行

普通访客仍按原定稿和牌面走。双队由领队带路，每场办一对，使用同场尚未离场的两张已发卡。两条路线分别从该场冻结路网的不同起读点出发，逐段沿登记的有向连廊到各自承诺厅，途中停靠区不得重复。队伍初在各自起点。实走只前往下一处，未走仍停在原处。每个厅外停靠区同一时刻只能有一队，厅内可以同时接纳两队。停发后已经登记的双队可继续走完。

派步台和现场台各用自己的库。轮件由派步台交给现场台，现场原执交回派步台。操作方可通过下列 JSON HTTP 接口转交两种材料。现场装妥轮件后，即使派步台停机也能办理本轮。轮件与原执完整转交，字段可随选用口径携带所需依据。

## 派步台

- `POST /walk-pairs` 收 `session_id`、`pair_id` 和 `teams`。`teams` 为两项数组，每项含 `card_id` 和 `route`，`route` 为含起点和承诺厅的节点数组。回执含 `session_id`、`pair_id`、`teams` 和 `positions`，`positions` 按卡号列登记时的起点。
- `POST /move-waves` 收 `pair_id`、`wave_id` 和 `cards`，`cards` 列一张或两张请求下一步的组内卡。同轮每队最多一步。签发回执含 `pair_id`、`wave_id`、`policy`、`mode`、`authorized` 和 `permit`。`authorized` 每项列 `card_id`、`from` 和 `to`。完整的 `permit` 可交给现场台。
- `POST /move-reports` 收 `wave_id` 和 `report`，`report` 是现场原执。成功返回 `{"report": <核回原执>}`。同一轮的原执可分别交回，先到的原执可以单独核收。
- `GET /move-waves/{wave_id}` 返回签发回执中的公开字段 `pair_id`、`wave_id`、`policy`、`mode`、`authorized`，另外给出 `reports`（已核回原执）与 `pending_cards`（仍欠终局的获权卡号）。查轮不签发、补办或核回。

每轮授出的任何实走组合、次序及中间落位都须使两队仍能走完。两步可共同兑现时，`mode` 为 `all`，两队在现场可任意先后办理。若仅一项请求可兑现，仅该项获权，`mode` 仍为 `all`。无可兑现项拒办且不占轮。对于两步各自可走却不能共办的情况，全馆统一公布 `policy`。`dispatch` 指派步台已定一项，并以 `all` 签出该项。`field` 指现场按首次实走裁决，以 `first_move` 列出两项。任何轮的签发回执均报告全馆采用的 `policy`。

## 现场台与出口

- `POST /field-waves` 收 `permit`，装妥返回含 `wave_id` 的回执。重投原轮件可取同一装件回执，当前办理结果可另查。
- `POST /field-moves` 收 `wave_id`、`move_id`、`card_id` 和 `outcome`。值班员记录本次实走用 `moved`，确认本队本轮未走用 `stayed`。成功返回原执，含 `pair_id`、`wave_id`、`card_id`、`move_id`、`outcome`、`from` 和 `to`。`from`、`to` 指该步的起讫位置，只有 `moved` 表示队伍到达 `to`。
- `GET /field-waves/{wave_id}` 返回 `wave_id` 和当时可复领的 `reports`。在 `first_move` 轮，记录一队实走时，仍无终局的另一队随即失去首办资格，现场查询提供该队 `excluded` 原执，带有相同的轮、队和步位字段，此项 `move_id` 为 `null`。已确认 `stayed` 的原执仍有效，确认未走也不抢占另一队的实走机会。两队均确认未走时本轮可按两份未走原执办结。
- 已核回一张卡的抵厅实走后，该卡可用原 `POST /departures` 办理离场，即使同轮另一张卡仍欠依据。未核实抵厅的参组卡返回 `202`，待离人数保持原值。普通卡及既有收场册照原样办领。

获权项都已有核回的终局才可签下一轮。未获权的项无需另报。拒绝不会改变队伍位置或消耗成功号。新增请求成功后按原号同参可复领，已装轮件、原执和核回进度在重开后继续可查。引用已知但对象、轮件、步位或成功请求参数不吻合返回 `409`，未知号返回 `404`，字段错误返回 `400`，等待已知案件的必要依据返回 `202`。

## 样例与运行

`samples/narrow-walk.json` 含同一份可正常开场的路网和两组领队路线。交叉组的两队若都走完第一步，就分别卡在 X、Y。直达组从 E 经 X、从 S 经 Y 到 W，首轮可以按两个先后次序走完。样例的普通牌面仍分别从 E 经 X、从 S 经 Y 指到 W。

`python3 -B walk_fixture.py baseline` 启动两端，经原接口办完一次普通开场、发离与封册，并重开读回。`python3 -B walk_fixture.py exercise` 在窄廊功能交付后实际办理交叉轮和两个先后次序的直达轮，输出实走原执和收场结果。现场端可由 `python3 -B walk_fixture.py --role field --db field.sqlite serve --port 8766` 独立启动。手工指定 `--port 0` 时从启动信息读取实际端口。

`.pointwise-runtime.json` 使用 `version` 1 和 `kind` `api`。`setup` 记录准备命令列表，`start`、`verify`、`demo` 分别记录启动、业务核验和演示的参数数组。启动绑定由 `${POINTWISE_HOST}` 和 `${POINTWISE_PORT}` 提供，服务仅接受 `127.0.0.1`，`/healthz` 为就绪入口。核验以业务断言为准，演示输出实际办理的结果。
