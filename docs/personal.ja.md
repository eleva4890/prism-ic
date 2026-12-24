[English](personal.md) · **日本語**

# Personal の権限と失効条件

[本体](../README.ja.md) · [操作手順](undine-hg1.ja.md) · [Stage 0](Stage0.md)

**対象は Epoch 1 の HG1（`W_dac`、`W_analog`/`W_digital` を含む `governance/plan.json` 検証済みの任意 Work 集合）。** Personal は個人の承認台帳。登録時にリポジトリごとに署名方式を固定する。`--mode undine` は測定環境の指定で、承認方式とは独立している。

| 承認モード | 登録・裁定・取消 | 信頼するもの |
|---|---|---|
| [Strict](yubikey-hg1.ja.md) | 初回に本人の YubiKey を登録。`approval_mode=strict` | Windows の確認画面、登録済み YubiKey、WebAuthn のユーザー検証 |
| [trustful](trustful-hg1.ja.md) | 未登録の対象で明示的に選択。`approval_mode=trustful` | 利用者の非 root アカウント、チャット／端末セッション、専用 Ed25519 鍵（Strict や HG2 には使用不可） |

同一登録でのモード変更、上書き、機器障害時の自動切替はできない。登録の指紋と署名方式を毎回照合する。旧 `prism.personal-owner/v1` の Ed25519 登録は `legacy`。使えるのは `--latest` と `--export-response` に限り、trustful に転用しない。

## 対象と前提

両モードとも本人、Gatekeeper の OS・時計・固定版とローカル台帳を信頼する。保存先は `~/.local/state/prism/personal-v1/<repo ID>/`（本人所有、0700、Git 外）。登録、裁定、Freeze は同じ HOME で管理し、Pi、CI、チップに秘密鍵や署名エージェントを渡さない。

**古い台帳への復元や末尾の削除は検出しない。** 取消前の台帳と Freeze が揃うと、取り消した承認で再び Work が許可され得る。YubiKey も台帳の最新性は保証しない。PC の復元後など、記録の完全性を確認できない場合は作業を停止する。

新規登録の形式は Strict が `prism.personal-yubikey-owner/v3`、trustful が `prism.personal-trustful-owner/v2`。以前の登録を自動変換したり上書きしたりしない。

## 判定と状態

Approve / Reject の期限は、[カードの発行](../packages/prism-cli/prism_runtime/approval.py)時の `issued_at` から [86,400 秒](../packages/prism-cli/prism_core/_hg1_table.py)（両端を含む）。回答待ちの時間も含む。受領時と台帳への追記直前に期限を検査する。時計が 1 秒戻った場合は単調時計で最大約 1.1 秒だけ回復を待つ。未来時刻の丸めや期限延長は行わない。記録時は台帳を排他ロックし、1 件ごとに新規ファイルを作成してファイルと親ディレクトリを同期する。読取り時は保存された受領時刻で再検証する。

Revoke は直前の承認の発行時刻以降かつ現在時刻以前であることを検査する。Approve / Reject の期限を過ぎても取り消せる。

| 操作 | 成功条件 | 結果・停止点 |
|---|---|---|
| 登録と取込 | 対象 origin、鍵を登録後、元の base で Pi 審査原本と測定を検証 | `review_imported`。記録の整合性のみ。モデルの実行主体は別に確認 |
| カード準備 | 固定版、PR、最新 CI、独立測定、原本が一致。VETO・機械的阻害なし | `ready_for_checkpoint`。本人への質問だけを許可 |
| Pi 前景回答 | 検証済みのカードに本人が回答し、対象の run が完了 | `awaiting_human_signature`。未署名の草案 |
| Approve / Reject | 対象と署名を再構成し、期限・連番・未使用の base と nonce を確認して保存 | `approved_pending_merge` または `rejected`。差し戻しは理由・追加制約・方針ヒントを返す。同じ base への再裁定は禁止 |
| 手動取込と有効化 | 承認後の merge commit の両親、tree、時刻、main、最新 CI と裁定が一致 | `frozen`。対象 Work の着手のみ。記録済みの承認には署名時の期限を再適用しない |
| Revoke | 直前の承認と次の記録番号を本人が署名。手動取込の前後とも可 | `revoked`。以後の Freeze と Work を拒否。既存の Git 履歴は維持 |

Approve / Reject の署名対象は `prism.personal-hg1/v1` の正規 JSON。repo ID、Epoch、PR、base / head / テストマージ、engine・CI、run / attempt、契約、測定、提出物、審査記録、公開鍵指紋、対象 Work、Watchlist、回答、時刻、確認 run、連番、直前の署名対象の digest を含む。最初の previous は null。署名対象には裁定と、登録・nonce・前景記録・資料・確認カードに結び付いた情報を含める。Strict は `prism.webauthn-hg1/v1`、trustful は `prism.trustful-hg1/v1` を使い、後者は OpenSSH の専用名前空間 `prism-trustful-hg1-v1` で署名する。旧形式、余分な項目、不一致、未来時刻、連番の欠落、重複は停止。旧方式や Mock への切替はない。

## 境界を確認する

- [運用の順序](undine-hg1.ja.md)と[台帳の確認](yubikey-hg1.ja.md#台帳の確認)。署名前に中断した場合は裁定を追加しない。
- [DAC Work](undine-work.ja.md) は承認された取込後の履歴と現在の Freeze を検証する。以前の成功表示や受領証だけで続行しない。
- [Core](../packages/prism-cli/prism_core/hg1.py) と [Lean の保証範囲](hg1-proof.ja.md)。抽象状態 `pending` と表示用の `approved_pending_merge` を区別する。台帳の再生だけでは Freeze を復元できない。
