[English](dag-proof.md) · **日本語**

# DAG の着手条件と失効の Lean 4 証明

[本体](../README.ja.md) · [HG1 の証明](hg1-proof.ja.md) · [予算の証明](budget-proof.ja.md)

**対象は [DAG のコンパイル](../packages/prism-cli/prism_core/dag.py)と[有効性の評価](../packages/prism-cli/prism_core/merkle.py)のうち、順序、着手条件、失効の伝播。** 測定値の正しさ、受領証の認証、SHA-256 の衝突耐性は証明しない。`Valid` は合格や昇格の権限にならない。

## 何を証明するか

[Lean の定義と証明](../formal/dag/Dag.lean)は、ノード数と辺の数を限定せずに次を示す。以下の G1 は `G1_walking_skeleton`、上流は `bind` の供給元を指す。

- `compile_sound` は、受理した DAG がすべてのノードを含み、各ノードが自分の供給元と解錠元より後に並ぶことを示す。G1 からの解錠は必ず `Frozen` を要求し、L2 / L3 Work は G1 を通らない解錠経路を持たない。
- `schedule_complete` は、正しい順序が一つでもあれば循環として拒否しないことを示す。
- `gate_first` と `start_needs_gate` は、G1 が有効かつ凍結済みでない限り、L2 / L3 Work が解錠されず、`verify` と `reverify` にもならないことを示す。
- `evaluate_fixpoint` は、並び順の 1 回の走査が、全ノードの判定式を同時に満たすことを示す。評価し直しても結果は変わらない。
- `valid_iff` は、有効の条件を過不足なく示す。記録した環境、ノード、入力が現在値と一致し、直接の上流がすべて有効な場合に限る。入力の追加、削除、変更はどれも失効させる。
- `valid_upstream` は、有効なノードの上流が、何段先でもすべて有効であることを示す。
- `early_cutoff` は、上流を変更しても、再検証後の公開ポート値が同じなら、下流の受領証をそのまま使えることを示す。

[Core の評価](../packages/prism-cli/prism_core/merkle.py)では、以前の受領証が有効なら、ロック中でも `status` は `Valid` のまま残る。このとき `unlocked` は `false`、`next` は `wait` になる。解錠後も有効なら `next` は `keep` に戻る。Lean の `starts` は `verify` または `reverify` に進めるかを表す。`wait` と `keep` の区別は [Merkle の回帰試験](../packages/prism-cli/tests/test_merkle.py)で検査する。

## 製品との境界

製品は Lean が生成したコードを使わない。[検査処理](../formal/dag/check.py)が、証明に使った定義を実行形式にし、製品の関数を直接呼んだ結果と比較する。

| Lean | 製品 | 照合する入力 |
|---|---|---|
| `compile` | `dag.compile_dag` | 3 ノードの各ゲート位置で、異なるノードの順序対ごとに辺なし・`bind`（`p0`）・`unlock`（`Pass` / `Frozen`）を全列挙。各組合せの Work 配置は 1 通り。さらに固定シードで 2〜7 ノードを生成。並び順、受理、拒否の種類を比較する |
| `evaluate`、`starts` | `merkle.evaluate_nodes` | 受領証の欠落、環境・ノード・入力の不一致、未凍結を混ぜた固定の乱数。有効、解錠、凍結、着手可否を比較する |

照合に含まないものは次のとおり。

- 評価の照合では、受領証を認証する `validated_passes` を、作った受領証をそのまま返す処理に置き換える。証明も、認証済みの受領証を受け取った後から始まる。認証は [Merkle の試験](../packages/prism-cli/tests/test_merkle.py)で検査する。
- DAG 文書の形式、名前、`write_scope`、重複した辺の検査は [DAG の試験](../packages/prism-cli/tests/test_dag.py)で検査する。
- 予算 Check の再計算は[予算の証明](budget-proof.ja.md)と Merkle の試験で扱う。
- Lean は指紋を抽象的な番号として扱う。異なる内容が同じ SHA-256 になる場合は考えない。

照合は有限個の入力で行うため、Python の実装が全入力で一致することの証明ではない。Python と Lean の処理系を信頼する。

## 再現方法

環境と許可する公理は [HG1 の証明](hg1-proof.ja.md#再現方法)と同じ。本体ルートで実行する。

```bash
python3 -I -B formal/dag/check.py
```

辺の種類、解錠条件、G1 の扱い、または有効性の条件を変える場合は、Lean の定義と証明も更新する。
