# templates のデプロイ保護を検証する

このディレクトリの Worker は GitHub の custom deployment protection rule 専用です。
初期状態では検証・本番とも承認できません。以下の実サービス操作は管理者が別途承認した後に限ります。
PR の CI は Node.js 組み込みの Web Crypto と SQLite、合成イベントと模擬 API で完結します。
Terraform はロックした provider で構文を検証し、mock_provider による plan で接続を確認します。
ローカルではリポジトリ直下で `mise install` 後に `mise run protection:test` を実行します。

## 1. 導入前に確認する

- 対象は `yororaji/templates` だけです。
  [templates #116](https://github.com/yororaji/templates/pull/116) の
  検証用 Environment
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
  トークンは 1Password に保存します。既に同名の Worker、DB、Queue があれば中止します。

## 2. 空の Worker、D1、Queue を管理端末で作る

### 管理範囲と変更元

[Cloudflare の IaC ガイド][iac] に沿い、同じ属性を両方のツールで更新して
次回の plan に差分が出たり、公開設定を巻き戻したりしないように担当を分けます。

- Terraform は [infra/main.tf](infra/main.tf) で Worker 本体、監査用 D1、検査用 Queue の
  3 資源を管理します。Worker の公開設定などは `ignore_changes` に含めています。
- Wrangler は [Worker コード](worker.mjs) と一緒に、DB・Queue の binding、Queue consumer、
  Worker ごとの公開設定を反映します。接続先と実行する版を合わせるためです。
  接続設定の正本は `main.tf` の `output "wrangler"` です。生成した JSON は手で編集しません。
- D1 内のテーブルはアプリの状態です。[SQL](migrations/) を追加し、Wrangler で順に適用します。
  秘密の値は Terraform に渡すと [state や plan に残り得る][sensitive] ため、
  1Password から Wrangler に渡します。
- GitHub App、Webhook と Environment の保護は手順 3・4 で管理者が確認します。
  この構成は workers.dev を使うため、独自ドメインや DNS レコード、Zone のルートは使いません。

### アカウント共通の workers.dev 名

[共通名][routing] は管理者がダッシュボードで確認し、既存の名前を維持します。
変更すると同じアカウントで workers.dev を使う他の Worker の URL にも影響します。
変更前に利用先を棚卸しし、Webhook の宛先も確認してください。

固定版 5.30.0 の [provider 登録一覧][provider] には、共通名の resource も data source もなく、
既存名を import できません。[script 用の import ID][script] は
`<account_id>/<script_name>` です。この資源と [Worker の subdomain 属性][worker] は
個別の公開設定を扱います。ここでは Wrangler の `workers_dev` と `preview_urls` で管理します。

共通名の API は [GET][get] に Workers Scripts Read または Write など、
[PUT][put] に Workers Scripts Write または Workers Admin が必要です。
手順 1 の [Workers Scripts Edit][permissions] は対象アカウントで両方を満たす書き込み権限です。
実際のトークンの範囲は管理者が確認してください。この手順で共通名を作成・改名しません。
将来 provider が対応したら、共通名は Git 管理外の `.mise/config.local.toml` からタスク経由で渡します。
3 資源とは分けて既存名を取り込み、変更なしを確認してから管理を移します。現時点では設定不要です。

### Mac と state を確認する

管理者専用の暗号化済み端末で、シェルのトレースやセッションの記録を切ります。
以下はすべてリポジトリ直下で、各行の結果を確認しながら一つずつ実行します。
[公式の mise](https://mise.jdx.dev/getting-started.html)、
Python 3.11 以降の `python3`、OpenSSL、[1Password CLI 2](https://developer.1password.com/docs/cli/)
を用意し、デスクトップアプリとの連携で対象の保管庫を開けるようにします。
`check` の既存テストには jq と PyYAML も必要です。

この構成では **local state を継続** します。管理端末を一台に限定し、同時操作を避けます。
`protection/infra/terraform.tfstate` とバックアップは暗号化し、別途復元できるよう保管します。
別端末や別 backend を含め既存の管理履歴がある場合、新規手順を始めないでください。
既存 state は移動・削除せず、保管先、lineage、serial、アカウントと実資源を照合します。
GCS への移行は保管先と権限、復旧方法を別途審査してから行います。
state が見つからない場合も、新規と判断して初期化してはいけません。

### 初回の準備

```bash
mise install
cp -n .mise/config.local.example.toml .mise/config.local.toml
```

Terraform、Node.js、Wrangler は [.mise/config.toml](../.mise/config.toml) の固定版を使います。
配布元や署名の検証が失敗したら中断し、検証を無効にしません。provider の lock も更新しません。
Git 管理外の `.mise/config.local.toml` で、対象の account ID は `protection_account` にだけ記入します。
`protection_token` には対象アカウントに限定した API トークンの 1Password 参照を記入します。
App 関連の欄は手順 3 で埋めます。設定に秘密の値を貼り付けず、環境変数にも export しません。

```bash
mise run tfinit
mise run tfcheck
mise run check
mise run protection:plan
```

`tfinit` は backend を無効にし、読み取り専用の lock で provider を準備します。
state やバックアップがあれば停止します。
`tfcheck` は毎回 fmt の検査、validate と mock provider のテストを実行し、実資源を変更しません。
`check` はこれに Worker、タスク、コメント認可のテストを加えます。
`protection:plan` は毎回新しい plan を検査し、適用せずに破棄します。
表示された account ID の末尾と資源名を確認します。
新規では Worker、D1、Queue の 3 件の作成だけが許可されます。
同名資源が存在しないことを管理画面でも再確認してください。

### 作成と公開

```bash
mise run protection:apply
mise run protection:output
mise run protection:migrate
mise run protection:deploy
```

`apply` はその場で plan を作り直します。対象を再確認し、端末で `apply` と入力したときだけ、
検査した一時ファイルの一致を確認して適用します。
[保存済み plan は Terraform 自体が再確認しません](https://developer.hashicorp.com/terraform/cli/commands/apply)。
既存 3 件がすべて変更なしなら適用を省略します。Wrangler の公開日時や設定、
D1 のサイズ・テーブル数、Queue の接続情報などは再取得時に変わり得ます。
同じ資源で適用が不要な場合に限り、指定した項目の変化を許容します。
部分作成、移動、想定外の差分や失敗時は停止し、
state と実資源を照合してください。再実行で修復や移行はしません。

`output` は local state と `terraform output -json wrangler` を照合し、
`protection/wrangler.json` を毎回再生成して上書きします。以降の 3 タスクは毎回、
Terraform の変更なしと生成設定の一致を確認し、端末での承認を求めます。
`migrate` は [未適用の SQL][d1] だけをリモート DB に適用します。適用済みのファイルを
編集しても再実行されません。修正は新しいファイルにして事前にレビューします。
`deploy` は差分の有無でスキップせず、再実行でも [新しい版を公開][versions] して
全トラフィックを切り替えます。処理中の CLI 出力は秘密保護のため非表示です。
管理画面で Worker、DB、Queue の接続と workers.dev URL を確認します。
未設定の Worker は承認しません。設定、state、plan、秘密をコミットしません。

## 3. 非公開の承認専用 App を登録する

[個人アカウントの登録画面](https://github.com/settings/apps/new) で所有者を確認し、
専用の一意な名前とリポジトリのホーム URL を入力します。以下は画面入力用の manifest 案です。
Webhook は当初無効にします。OAuth ログインやユーザー認可は使いません。

```json
{
  "name": "<unique-private-name>",
  "url": "https://github.com/yororaji/cloudflare-terraform",
  "public": false,
  "hook_attributes": {
    "url": "https://templates-deployment-protection.<subdomain>.workers.dev/github",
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

登録時は `<subdomain>` を既存の共通名に置き換え、手順 2 で確認したホスト名と照合します。

- Only on this account を選び、SSL 検証を有効にします。Administration、Pull requests、
  Actions write、Contents write は不要です。既存の同期用 App は流用しません。
- 1Password でランダムな英数字 64 文字の Webhook secret を生成・保存し、App に設定します。
  App 設定で秘密鍵を発行し、PEM を 1Password のドキュメントに格納します。
  ダウンロードした作業用コピーを安全に削除します。
- Install App から Only select repositories で `yororaji/templates` のみ選択します。
  App ID（Client ID と区別）、installation ID、repository ID、許可する実行者の user ID、
  workflow ID は設定画面や管理者の REST 読み取りで確認します。実行者はログイン名に依存しません。
- [policy.example.json](policy.example.json) を 1Password のテキスト欄に複製します。
  ID は引用符を外して正の整数にし、version は変更ごとに新しい英数字・ハイフン・下線の識別子にします。
  検証用 commit は人がレビューした main の完全な 40 桁 SHA です。commit が workflow と
  スクリプトをまとめて固定します。main 更新時は再審査し、自動追従させません。
  最初は両方の enabled を false にします。未使用の pilot の値はプレースホルダーのままで構いません。

ローカル設定に App ID、installation ID、秘密鍵の保管庫と Document 名、
Webhook secret と policy のフィールド参照を記入します。App の Webhook は無効のままにします。

```bash
mise run protection:secrets
```

タスクは `op document get` で鍵を取り出し、RSA 鍵を検査して PKCS#8 に変換します。
`op read` で残りの 2 件を読み、アプリとリポジトリの ID、両ルールが無効であることを確認します。
3 件とも準備できたら端末で `secrets` と入力します。
[Worker secrets][secrets] は
`APP_KEY`、`WEBHOOK_SECRET`、`POLICY` の順で `wrangler secret put` の標準入力に渡します。
各 put は個別に新しい版を即時公開します。`secrets` は初回専用で、再実行しても
既存の秘密が 1 件でもあれば登録前に停止します。失敗時は Webhook を有効にせず、
管理画面で登録済みの名前を確認し、復旧方法を個別に判断します。

[secrets]: https://developers.cloudflare.com/workers/configuration/secrets/

## 4. 検証用ルールだけを接続する

1. App の Webhook を有効にし、購読を Deployment protection rule に限定します。
   ping は判定対象外です。
   [gh-terraform #99](https://github.com/yororaji/gh-terraform/pull/99) はマージだけでは未反映です。
   別途承認された管理作業で Environment と main 制約を反映してから、
   GitHub provider 6.11.1 ではカスタムルールを扱えないため、管理者が一度
   Settings → Environments → deployment-protection-probe →
   Deployment protection rules
   で専用 App を選んで保存します。以降は設定差分を点検します。承認 App に管理権限を渡しません。
2. **各起動の直前に読み取り確認します。**
   [存在しない Environment は起動時に保護なしで自動作成され得ます](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/manage-environments)。
   管理画面または管理者の GET で名前が正確に `deployment-protection-probe` であること、
   branch policy が main ブランチのみ、手動 reviewer が期待どおり、管理者バイパス不可、
   期待した App ID のルールが有効であることを確認します。いずれかが未確認なら起動しません。
   確認対象は `/repos/yororaji/templates/environments/deployment-protection-probe` と
   配下の `deployment-branch-policies`、`deployment_protection_rules` です。
3. 検証の実行許可を得て、まず無効時の拒否を確認します。次に version を更新し、
   probe.enabled のみ true にして別途審査した手順で POLICY を再登録します。
   初期設定タスクは使用できません。許可された実行者が main で新規に起動し、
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

本番の `templates-sync-pilot` は凍結中です。`pilot.target` は旧所有者名を含む
[policy.example.json](policy.example.json) と Worker の固定値のままです。
現所有者名に置き換えて有効化したり、旧同期スクリプトを実行したりしません。
再開には対象、ソース、実行者、preflight、再実行防止と手動保護の別審査が必要です。

## 監査・復旧・撤回

- 担当者は実行中に [GitHub のステータス報告](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/create-custom-protection-rules)
  と App の Recent Deliveries、Queue の失敗数、D1 を確認します。外部通知先はありません。
  監査用の読み取り権限で `protection/` から
  次のクエリを実行し、 run、deployment、delivery、SHA、版、理由、試行回数、時刻（Unix ミリ秒）を照合します。
  受信と検査の間に POLICY の内容が変われば、版が同じでもダイジェストの不一致で拒否します。

  ```bash
  wrangler d1 execute DB --remote --command \
    "SELECT * FROM checks ORDER BY received DESC LIMIT 20"
  ```

  本文、JWT、鍵は記録しません。保管期間を管理者が決め、期限を過ぎて確定した行だけを対象に整理します。

- 署名や識別情報が不正な要求には応答だけを返します。受け付け期限は deployment 作成から 10 分です。
  不適合は rejected、通信障害時は承認せず、最終送信前なら 65 秒後に最大 4 回再試行します。
  [再配送でも delivery ID は同じです](https://docs.github.com/en/webhooks/using-webhooks/best-practices-for-using-webhooks)。
  受信時の 2xx だけで判定完了とみなしません。queued のままなら期限内に 15 秒以上あけて
  同じ配送を手動再送できます。最終送信前の失敗は run と attempt から検査し直します。
  checking のリースは 60 秒です。sending は送信結果不明で、自動再送しません。
  sending の場合は管理者が `GET /repos/yororaji/templates/actions/runs/{run_id}` の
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

[iac]: https://developers.cloudflare.com/workers/platform/infrastructure-as-code/
[sensitive]: https://developer.hashicorp.com/terraform/language/manage-sensitive-data
[routing]: https://developers.cloudflare.com/workers/configuration/routing/workers-dev/
[provider]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/internal/provider.go
[script]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/docs/resources/workers_script_subdomain.md#import
[worker]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/docs/resources/worker.md#nestedatt--subdomain
[get]: https://developers.cloudflare.com/api/workers/subdomains/methods/get/
[put]: https://developers.cloudflare.com/api/workers/subdomains/methods/update/
[permissions]: https://developers.cloudflare.com/fundamentals/api/reference/permissions/
[d1]: https://developers.cloudflare.com/workers/wrangler/commands/d1/#d1-migrations-apply
[versions]: https://developers.cloudflare.com/workers/versions-and-deployments/
