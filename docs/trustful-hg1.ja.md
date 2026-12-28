[English](trustful-hg1.md) · **日本語**

# trustful で HG1 を確定する

[承認方式と効力](personal.ja.md) · [審査から有効化まで](undine-hg1.ja.md) · [Strict の本人操作](yubikey-hg1.ja.md)

YubiKey・FIDO2 SDK・専用 OS アカウント切替は不要。`trustful` モードでは、非 root のローカルユーザー自身（Claude Code / Codex / Antigravity / Pi のチャット経由を含む）が、登録時に自動生成したリポジトリ専用 Ed25519 鍵で HG1 の承認・差し戻し・取消を行える。**同じ UID のプロセスは署名可能**なため、`trustful` はローカル／個人の HG1 開発専用であり、`Strict` 登録済みのリポジトリや `HG2`（Tapeout 提出）には一切使えない。

## 準備と登録

1. 同じリリースの `PRISM_CLI`、`pins`、`REPO_ID`、`REPO`、対象 checkout を用意し、`"$PRISM_CLI" hg1-trustful --help` と `/usr/bin/ssh-keygen` の利用可否を確認する。
2. **未登録の対象に限り**、元審査の base で次を実行する。チャット経由の非対話実行では `--confirm-register` を付け、対話端末で確認する場合は省略する。

```bash
trustful=(hg1-trustful "${pins[@]}" --repo-id "$REPO_ID")
"$PRISM_CLI" "${trustful[@]}" --root "$CHIP" --register \
  --repo "$REPO" --approver "$APPROVER" --confirm-register
```

成功時は `registered`、`approval_mode=trustful`、鍵の指紋が返る。秘密鍵 `signer` は[登録ディレクトリ](personal.ja.md#対象と前提)内に `0600` で保存される。

## 回答の確定と取消

審査取込と独立 CI 照合の後、`hg1-decision` で `ready_for_checkpoint` のカード（`subject_sha256` および開発計画 `governance/plan.json` の `plan_sha256` を含む）を確認する。

### チャット／非対話での承認・差し戻し

確認済みの `SUBJECT_SHA256` を明示して実行する（1 文字でも違えば拒否される）：

```bash
# チャット経由で直接 Approve（subject_sha256 と開発計画に完全結合）
"$PRISM_CLI" "${trustful[@]}" --root "$MERGE_ROOT" \
  --decision Approve --confirm-subject "$SUBJECT_SHA256"

# 理由付きで Reject
"$PRISM_CLI" "${trustful[@]}" --root "$MERGE_ROOT" \
  --decision Reject --confirm-subject "$SUBJECT_SHA256" \
  --reason "余裕不足" --constraints "全コーナーを再確認" --hints "サイズを見直す"
```

既存の Pi 前景確認 run を使う場合は `--checkpoint-run "$CHECKPOINT_RUN"` を指定する（対話端末、または `--confirm-subject "$SUBJECT_SHA256"` で非対話確定）。`approved_pending_merge` の後も[手動マージと有効化](undine-hg1.ja.md)が必要。

### 取消

直前の承認を取り消す場合（チャット経由は `--confirm-repo-id "$REPO_ID"` を付与、対話端末では省略可）：

```bash
"$PRISM_CLI" "${trustful[@]}" --root "$CHIP" --revoke --confirm-repo-id "$REPO_ID"
```

[台帳の確認](yubikey-hg1.ja.md#台帳の確認)は Strict と共通。

## 汎用チップのHG1審議

`prism.ralplan/v2` の `REVIEW_COMPLETE` は監査の実施完了を示します。`ralplan-check` が合格したら、REVISE・REJECT・Oracleの重大指摘を含め、全巡の記録を `HG1_REVIEW.md` で所有者に提示してください。両フラグが false の前提は全巡分を確認し、異議とまとめて本人が明示受容した場合のみ `--accept-review-dissent <review_acceptance_sha256>` を指定します。予算の増額は含みません。該当前提がなく `review_dissent_count` が正の場合、チャット承認には本人の明示的な一括受容と、対象に一致する `--accept-review-dissent <review_dissent_sha256>` が必要です。必須検査とHG2の合否条件は免除されません。v1記録を移行するには再審議してください。
