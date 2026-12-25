[English](budget-proof.md) · **日本語**

# 予算の保存と合成の Lean 4 証明

[本体](../README.ja.md) · [Budget Audit](../packages/prism-cli/examples/atomic/BUDGET.ja.md) · [HG1 の証明](hg1-proof.ja.md)

**対象は [Core の予算計算](../packages/prism-cli/prism_core/budget.py)のうち、集計、丸め、Level 1 の移譲計算。** 測定値の正しさ、独立雑音という仮定、受領証の認証は証明しない。Level 1 の移譲は Mock 専用で、証明があっても適用や承認の権限は生じない。

## 何を証明するか

[Lean の定義と証明](../formal/budget/Budget.lean)は、ブロック数と値の大きさを限定せずに次を示す。

- `blocks_compose` は、各ブロックの実測が割当以下で、割当の集計が上限に収まれば、実測の集計も上限に収まることを示す。単純和（Sum）と二乗和平方根（RSS）の両方で成り立つ。
- `used_verdict` は、切上げた使用量による判定が、丸めない判定と一致することを示す。RSS では二乗和どうしを比較する。`root_spec` と `le_root` は整数平方根の定義を裏付ける。
- `ceil_verdict` は、pW から nW のような粗い単位への切上げが、超過を隠さず、作りもしないことを示す。`ppm_sign` は、ppm に切捨てた余裕が負になるのは制約違反のときだけであることを示す。
- `leave_best` は、移譲後に譲与側へ残す量が、上限を守る最大の整数で、譲与側の実測を下回らないことを示す。`leave_none` は、計算が拒否した場合に、条件を満たす量が一つも存在しないことを示す。
- `prior_counts_safe` は、移譲を受理した時点で、以前の履歴の全ペアが方向を問わず上限内だったことを示す。別のペアの上限超過も見逃さない。
- `transfer_safe` は、受理した移譲が全軸の上限を守り、受領側の要求と譲与側の実測を満たし、他のブロックを変えないことを示す。`transfer_closes` は、他のブロックの実測も割当内なら、移譲のきっかけになった試行を含む実測全体が上限に収まることを示す。
- `step_bounded` と `chain_bounded` は、任意の要求列の後も上限が守られることを示す。同じ組の移譲は方向を問わず 2 回までなので、`pairs_length` と合わせて、n ブロックで受理される移譲は最大 n(n−1) 回になる。

## 製品との境界

製品は Lean が生成したコードを使わない。[検査処理](../formal/budget/check.py)が、証明に使った定義を実行形式にし、製品の関数を直接呼んだ結果と比較する。

| Lean | 製品 | 照合する入力 |
|---|---|---|
| `used`、`Fits`、`total` | `budget.combine` | 小さな値の全組合せ、完全平方の前後、JSON の安全な整数の上限付近 |
| 切上げと ppm | `dac_work.audit`、`atomic._ppm` | 単位の境界、正負の余裕、固定した乱数 |
| `transfer` | `budget.transfer` | 2〜4 ブロックの連続した移譲。受理と拒否の両方に加え、受理できた要求の履歴だけを別ペアの上限超過に替えた 128 例 |

Lean の自然数には上限がない。製品は集計が 2^53 以上になると拒否する。検査は、その拒否が該当する値だけで起きることも確認する。

`transfer` の証明は、監査結果の指紋、Epoch、ブロックの状態、受領証の有無を確認した後から始まる。検査は、受理される要求の前提を一つずつ崩し、製品が拒否することを確認する。監査結果の作成、測定の再生、Git への反映は [ECO の試験](../packages/prism-cli/tests_legacy/test_eco.py)で検査する。

照合は有限個の入力で行うため、Python の実装が全入力で一致することの証明ではない。Python と Lean の処理系を信頼する。

[参照回路](buffer-bank.ja.md#予算と統合)の反映条件は `applicable_iff` と `veto_stops` で検査する。Level 1、探索打切り、現状態一致、両 Work の再測定一致、予算内、非 VETO の 6 条件について、全 64 通りを `meso.apply_allowed` と照合する。証明の対象は論理条件であり、EDA 測定の正しさ、DB の永続性、GitHub の真正性は含まない。

## 再現方法

環境と許可する公理は [HG1 の証明](hg1-proof.ja.md#再現方法)と同じ。本体ルートで実行する。

```bash
python3 -I -B formal/budget/check.py
```

軸、集計規則、同じ組の移譲回数、または移譲の計算を変える場合は、Lean の定義と証明も更新する。
