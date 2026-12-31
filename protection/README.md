# templates のデプロイ保護を検証する

このディレクトリの Worker は GitHub の custom deployment protection rule 専用です。
初期状態では検証・本番とも承認できません。以下の実サービス操作は管理者が別途承認した後に限ります。
PR の CI は Node.js 組み込みの Web Crypto と SQLite、合成イベントと模擬 API で完結します。
Terraform はロックした provider で構文を検証し、mock_provider による plan で接続を確認します。
ローカルではリポジトリ直下で `mise install` 後に `mise run protection:test` を実行します。

## 1. 導入前に確認する

- 対象は `y-writings/templates` だけです。[templates #116](https://github.com/y-writings/templates/pull/116) の検証用 Environment
  `deployment-protection-probe` と同名の `.github/workflows/deployment-protection-probe.yml`
  をレビューします。保護された main ブランチだけを許可し、同名タグを許可せず、
  管理者のバイパスを禁止します。permissions は空で secret も付けず、
  `workflow_dispatch` で `preflight` が成功した後にだけ Environment を参照する
  `probe` が無操作で終了することを確認します。ルールを付けるまで起動しません。
- 既存の手動 reviewer、バイパス禁止、リポジトリ側の保護設定は維持します。
  GitHub のプランで対象リポジトリにカスタムルールが使えることを確認します。
- Cloudflare の対象アカウントで Workers Free と workers.dev サブドメイン、
  D1、Queues の利用可否と残枠を確認します。Free のまま使えない場合は中止します。
  [Workers の制限](https://developers.cloudflare.com/workers/platform/limits/) は
  HTTP で CPU 10 ms、1 日 10 万リクエストです。
  [Queues の料金](https://developers.cloudflare.com/queues/platform/pricing/) と
  [保持期間](https://developers.cloudflare.com/queues/platform/limits/)、
  [D1 の上限](https://developers.cloudflare.com/d1/platform/limits/) も確認します。
  再試行も消費します。自動課金への移行は行いません。
- ローカル専用の期限付き Cloudflare API トークンを対象アカウントに限定して用意します。
  Workers Scripts Edit、D1 Edit、Queues Edit を用途別に絞り、DNS、Zone、課金管理は付与しません。
  1Password でトークンと account ID を保存します。既に同名の Worker、DB、Queue があれば中止します。

## 2. 空の Worker、D1、Queue を管理端末で作る

[Cloudflare の IaC ガイド](https://developers.cloudflare.com/workers/platform/infrastructure-as-code/)
に沿って Terraform は Worker 本体と D1、Queue を所有します。
Wrangler がコード、バージョン、公開設定、binding、consumer、秘密、DB 内のスキーマを管理します。
Terraform で Worker のバージョンや秘密を管理しません。
暗号化された作業領域を使い、state とバックアップは管理者だけが読めるよう保管します。
端末のトレースとログ保存は切ります。以降は `protection/` 内で実行します。
1Password の参照先は自分の保管庫に合わせます。

```bash
set -euo pipefail
umask 077
export CLOUDFLARE_ACCOUNT_ID="$(op read op://Vault/Gate/account)"
export TF_VAR_account_id="$CLOUDFLARE_ACCOUNT_ID"
export CLOUDFLARE_API_TOKEN="$(op read op://Vault/Gate/cloudflare)"
terraform -chdir=infra init -lockfile=readonly
terraform -chdir=infra validate
terraform -chdir=infra plan
# 新規 3 件のみであることを再度確認して対話承認
terraform -chdir=infra apply
terraform -chdir=infra output -json wrangler > wrangler.json
wrangler d1 migrations apply DB --remote
wrangler deploy
```

未設定の Worker は承認しません。表示された workers.dev URL を控えます。
`wrangler.json` は各端末で再生成し、ID、環境変数、秘密、state、plan はコミットしません。

## 3. 非公開の承認専用 App を登録する

[個人アカウントの登録画面](https://github.com/settings/apps/new) で所有者を確認し、
専用の一意な名前とリポジトリのホーム URL を入力します。以下は画面入力用の manifest 案です。
Webhook は当初無効にします。OAuth ログインやユーザー認可は使いません。

```json
{
  "name": "<unique-private-name>",
  "url": "https://github.com/y-writings/cloudflare-terraform",
  "public": false,
  "hook_attributes": {
    "url": "https://<worker>.<subdomain>.workers.dev/github",
    "active": false
  },
  "default_permissions": {
    "actions": "read",
    "contents": "read",
    "deployments": "write",
    "metadata": "read"
  },
  "default_events": ["deployment_protection_rule"]
}
```

- Only on this account を選び、SSL 検証を有効にします。Administration、Pull requests、
  Actions write、Contents write は不要です。既存の同期用 App は流用しません。
- 1Password でランダムな英数字 64 文字の Webhook secret を生成・保存し、App に設定します。
  App 設定で秘密鍵を発行し、PEM を 1Password のドキュメントに格納します。
  ダウンロードした作業用コピーを安全に削除します。
- Install App から Only select repositories で `y-writings/templates` のみ選択します。
  App ID（Client ID と区別）、installation ID、repository ID、許可する実行者の user ID、
  workflow ID は設定画面や管理者の REST 読み取りで確認します。実行者はログイン名に依存しません。
- [policy.example.json](policy.example.json) を 1Password のテキスト欄に複製します。
  ID は引用符を外して正の整数にし、version は変更ごとに新しい英数字・ハイフン・下線の識別子にします。
  検証用 commit は人がレビューした main の完全な 40 桁 SHA です。commit が workflow と
  スクリプトをまとめて固定します。main 更新時は再審査し、自動追従させません。
  最初は両方の enabled を false にします。未使用の pilot の値はプレースホルダーのままで構いません。

[Worker secrets](https://developers.cloudflare.com/workers/configuration/secrets/) には標準入力で渡します。
各 put で即時デプロイされるため順序を守ります。鍵は PKCS#8 に変換します。

```bash
op document get GateKey | openssl pkcs8 -topk8 -nocrypt | wrangler secret put APP_KEY
op read --no-newline op://Vault/Gate/webhook | wrangler secret put WEBHOOK_SECRET
op read --no-newline op://Vault/Gate/policy | wrangler secret put POLICY
```

## 4. 検証用ルールだけを接続する

1. App の Webhook を有効にし、購読を Deployment protection rule に限定します。
   ping は判定対象外です。[gh-terraform #99](https://github.com/y-writings/gh-terraform/pull/99) はマージだけでは未反映です。
   別途承認された管理作業で Environment と main 制約を反映してから、
   GitHub provider 6.11.1 ではカスタムルールを扱えないため、管理者が一度
   Settings → Environments → deployment-protection-probe → Deployment protection rules
   で専用 App を選んで保存します。以降は設定差分を点検します。承認 App に管理権限を渡しません。
2. **各起動の直前に読み取り確認します。**
   [存在しない Environment は起動時に保護なしで自動作成され得ます](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)。
   管理画面または管理者の GET で名前が正確に `deployment-protection-probe` であること、
   branch policy が main ブランチのみ、手動 reviewer が期待どおり、管理者バイパス不可、
   期待した App ID のルールが有効であることを確認します。いずれかが未確認なら起動しません。
   確認対象は `/repos/y-writings/templates/environments/deployment-protection-probe` と
   配下の `deployment-branch-policies`、`deployment_protection_rules` です。
3. 検証の実行許可を得て、まず無効時の拒否を確認します。次に version を更新し、
   probe.enabled のみ true にして POLICY を再登録します。許可された実行者が main で新規に起動し、
   同じ run ID と attempt 1 について次を個別に記録します。
   まず App の承認表示と D1 の done・approved を照合し、手動承認待ちで止まることを確認します。
   その後 reviewer が手動承認した履歴を確認し、最後に probe のログで
   `deployment-protection-probe reached` を確認します。到達だけでは App 承認の証拠になりません。
   許可外の実行者、再実行、再配送で承認が増えないことも別途許可された範囲で確認します。
4. [署名検証](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries)
   と D1 保存、Queue 投入までを Webhook 応答の 10 秒以内に収めます。
   後段は 1 件ずつ処理し、5 分有効な App JWT から対象リポジトリ限定の installation token を取得し、
   処理後に失効を試みます。失効失敗時は GitHub の有効期限まで残り得ます。
   実配送で Content-Length、128 KiB 上限、ref、callback URL、run の waiting、
   job の run_attempt を照合します。HTTP と Queue の両方で暗号処理を含む CPU 時間、
   外部通信の実時間、再試行数と無料枠を実測します。超過や仕様差異があれば停止します。
5. 作業後にトークン等の環境変数を unset し、管理セッションを閉じます。

## 本番は別審査

`templates-sync-pilot` の初回有効化には検証結果を添えて別の明示承認を得ます。
`.github/workflows/templates-sync-pilot.yaml` と `scripts/sync_pilot.py` を同じ commit で確認し、
固定 confirmation、対象のベース、ソース、差分、実行者、preflight 条件まで審査します。
pilot.source はスクリプトの SOURCE の完全な SHA、target は `y-writings/pr-title-action` です。
run API の任意入力は判断材料に使いません。承認済み commit のスクリプト定数と
同じ attempt の preflight 成功を要求します。承認後にだけ専用ルールと pilot の設定を反映します。
手動 reviewer 解除にはさらに別の承認が必要です。管理者バイパスは禁止のままです。

## 監査・復旧・撤回

- 担当者は実行中に [GitHub のステータス報告](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/create-custom-protection-rules)
  と App の Recent Deliveries、Queue の失敗数、D1 を確認します。外部通知先はありません。
  `wrangler d1 execute DB --remote --command "SELECT * FROM checks ORDER BY received DESC LIMIT 20"`
  で run、deployment、delivery、SHA、版、理由、試行回数、時刻（Unix ミリ秒）を照合します。
  受信と検査の間に POLICY の内容が変われば、版が同じでもダイジェストの不一致で拒否します。
  本文、JWT、鍵は記録しません。保管期間を管理者が決め、期限を過ぎて確定した行だけを対象に整理します。
- 署名や識別情報が不正な要求には応答だけを返します。受け付け期限は deployment 作成から 10 分です。
  不適合は rejected、通信障害時は承認せず、最終送信前なら 65 秒後に最大 4 回再試行します。
  [再配送でも delivery ID は同じです](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。
  受信時の 2xx だけで判定完了とみなしません。queued のままなら期限内に 15 秒以上あけて
  同じ配送を手動再送できます。最終送信前の失敗は run と attempt から検査し直します。
  checking のリースは 60 秒です。sending は送信結果不明で、自動再送しません。
  sending の場合は管理者が `GET /repos/y-writings/templates/actions/runs/{run_id}` の
  run_attempt と状態、同じ URL 配下の `/approvals` の履歴、Actions 画面の App の判定を照合します。
  手動承認と区別できない場合や証跡不足では未確定のまま停止し、過去の承認を再送しません。
  done は GitHub の 204 確認済みです。最終照会と送信は原子的ではなく、API に attempt を指定する前提条件はありません。
  実行側でも後続ジョブ自体に初回限定の条件を設けます。pilot は後続ジョブ単体の再実行を
  防げることを別途確認できるまで有効化しません。
- 10 分経っても確定しなければ人が GitHub 側の実行結果を照合し、保留中なら中止します。
  障害を解消して新規 run で再確認します。DB の状態を巻き戻したり、手動で迂回したりしません。
- 停止時は実行を止め、保留分を取り消し、両 policy を無効化して版を更新します。
  緊急時は installation を停止し、鍵を失効させます。撤回は手動保護を確認した上で管理者が
  対象ルールを外し、Webhook と installation を停止します。監査を保全し、資源削除は別途判断します。
  定期交換は停止中に新鍵を登録して旧鍵を失効し、Webhook secret も両側で更新します。
  検証からやり直してから再開します。
