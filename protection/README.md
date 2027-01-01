# templates のデプロイ保護を検証する

このディレクトリの Worker は GitHub の custom deployment protection rule 専用です。
初期状態では検証・本番とも承認できません。以下の実サービス操作は管理者が別途承認した後に限ります。
CI の Worker テストには Node.js 組み込みの Web Crypto と SQLite、合成イベントと模擬 API を使います。
Terraform はロックした provider で構文を検証し、mock_provider による plan で接続を確認します。
リポジトリ直下で `mise install` 後、初回と開発用の依存の更新時に
`mise run protection:deps` で開発用の依存を入れます。
`mise run protection:typecheck` は `src/` の JSDoc と Workers の型を使い、
`tsc --noEmit` で配布ファイルを生成せずに検査します。
外部 JSON の型は想定する形式を表します。型注釈による実行時の検証はありません。
`mise run protection:test` は Node.js で合成テストを実行します。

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
  トークンは 1Password に保存します。

## 2. 管理端末と既存資源を確認する

### Terraform で配備し、Wrangler で SQL を適用する

[worker.mjs](src/worker.mjs) と [github.mjs](src/github.mjs) はビルド不要の ES modules です。
Terraform はこの 2 ファイルをそのまま読み込むため、JSDoc だけの変更でも適用時に新しい版が公開されます。
Durable Objects はなく、公開は管理者が必要なときだけ行います。
[infra/main.tf](infra/main.tf) でコード、接続先、秘密、公開を一緒に変更します。
[Terraform と Wrangler][iac] が同じ属性を更新して差分を戻し合うことを避けます。

- Terraform は Worker 本体、監査用 D1、検査用 Queue と、次の 2 資源を管理します。
  [Worker の版][version] に両ファイル、互換日、DB と CHECKS の binding、
  接続先 ID の `plain_text` 2 件と `secret_text` 3 件を含め、`deploy = true` で新しい版に全トラフィックを切り替えます。
  [Queue consumer][consumer] は公開後に接続し、最大 1 件、待ち時間 1 秒、再試行 4 回にします。
- Wrangler の担当はアプリの状態を変える [D1 の SQL](migrations/) だけです。
  旧 `protection:output`、`protection:deploy`、`protection:secrets` は廃止しました。
  手元の旧 `wrangler.json` は使用しません。手動での再公開や秘密の上書きも避けます。
- GitHub App、Webhook と Environment の保護は管理者が設定します。
  独自ドメイン、DNS レコード、Zone のルートは使用しません。

### アカウント共通の workers.dev 名

[共通名][routing] は管理者がダッシュボードで確認し、既存の名前を維持します。
変更すると同じアカウントで workers.dev を使う他の Worker の URL にも影響します。
変更前に利用先を棚卸しし、Webhook の宛先も確認してください。

固定版 5.30.0 の [provider 登録一覧][provider] には、共通名の resource も data source もなく、
既存名を import できません。[script 用の import ID][script] は
`<account_id>/<script_name>` です。この資源と [Worker の subdomain 属性][worker] は
個別の公開設定を扱います。Terraform の Worker 本体で `subdomain.enabled = true`、
`previews_enabled = false` とし、script 用の別資源は作りません。

共通名の API は [GET][get] に Workers Scripts Read または Write など、
[PUT][put] に Workers Scripts Write または Workers Admin が必要です。
手順 1 の [Workers Scripts Edit][permissions] は対象アカウントで両方を満たす書き込み権限です。
実際のトークンの範囲は管理者が確認してください。この手順で共通名を作成・改名しません。
将来 provider が対応したら、共通名は Git 管理外の `.mise/config.local.toml` からタスク経由で渡します。
この構成とは分けて既存名を取り込み、変更なしを確認してから管理を移します。現時点では設定不要です。

### Mac と state を確認する

管理者専用の暗号化済み端末で、シェルのトレースやセッションの記録を切ります。
以下はすべてリポジトリ直下で、各行の結果を確認しながら一つずつ実行します。
[公式の mise](https://mise.jdx.dev/getting-started.html)、
OpenSSL、[1Password CLI 2](https://developer.1password.com/docs/cli/)
を用意し、デスクトップアプリとの連携で対象の保管庫を開けるようにします。
`check` には jq も必要です。Python とテスト用の PyYAML は次の手順で導入します。

**秘密の値が local state と保存 plan に残ります。** gh-terraform と共通の運用上の課題です。
[`sensitive`][sensitive] は表示を抑えるだけです。state、バックアップ、一時領域は
管理者だけが読める暗号化領域に置き、管理端末を一台に限定して同時操作を避けます。
生の plan、`terraform show -json`、デバッグログや障害時のダンプを表示・共有しません。
異常終了後は残った一時 plan やダンプを機密として扱い、確認後に安全に処分します。
`protection/infra/terraform.tfstate` とバックアップは暗号化し、別途復元できるよう保管します。
別端末や別 backend を含め既存の管理履歴がある場合、新規手順を始めないでください。
既存 state は移動・削除せず、保管先、lineage、serial、アカウントと実資源を照合します。
GCS への移行は保管先と権限、復旧方法を別途審査してから行います。
state が見つからない場合も、新規と判断して初期化してはいけません。

### 新規と移行を区別する

- 新規の場合は、対象アカウントに同名の Worker、DB、Queue がないことを確認します。
- 既存または途中の場合は、Webhook を停止し、保留中の要求と Queue を確認します。
  暗号化バックアップを確保し、state の 3 資源と実際の ID、現行の版、秘密の参照先、
  consumer と適用済み SQL を照合します。3 資源の Terraform アドレスは維持します。
  旧 output の削除は state 内だけです。既存の版を流用せず、手順 4 で新しい版を公開します。
- 以前の consumer があれば重複作成せず、別途承認した移行で先に
  `cloudflare_queue_consumer.checks` に [既存 ID][consumer] を取り込みます。
  import ID は `<account_id>/<queue_id>/<consumer_id>` です。
  実資源と state が一致しない場合や 3 資源が揃わない場合は通常手順を中断し、
  別途復旧・取り込みを審査します。state を消してやり直さないでください。

### ツールの準備

`.mise/config.local.toml` の `[tools]` に一時的に `python = "3.13"` を追加した場合は、
その行だけを削除してから実行します。ほかのローカル設定は残してください。

```bash
mise install
mise exec -- python3 -c 'import sys, tomllib; print(sys.version)'
cp -n .mise/config.local.example.toml .mise/config.local.toml
```

Python、Terraform、Node.js、Wrangler は [.mise/config.toml](../.mise/config.toml) の固定版を使います。
表示された Python の版が設定と一致することを確認します。
配布元や署名の検証が失敗したら中断し、検証を無効にしません。provider の lock も更新しません。
Git 管理外の `.mise/config.local.toml` で、対象の account ID は `protection_account` にだけ記入します。
`protection_token` には対象アカウントに限定した API トークンの 1Password 参照を記入します。
App 関連の欄は手順 3 で埋めます。設定に秘密の値を貼り付けず、環境変数にも export しません。

```bash
# 新規のみ
mise run tfinit
# 既存の場合は初期化済みの管理端末でここから実行
mise run protection:deps
mise run check
```

`tfinit` は backend を無効にして lock を読み取り専用で使います。state やバックアップがあれば停止します。
`protection:deps` は npm ci で lockfile から開発用の依存を復元し、インストールスクリプトを無効にします。
同じタスクが固定版の Python で `tests/.venv` を作り、ハッシュを照合して PyYAML を入れます。
Python の版を変更するときは既存のテスト用仮想環境を退避し、作り直してください。
`check` は `tfcheck`（fmt、validate、mock provider のテスト）、Worker の型検査とテスト、
タスクとコメント認可の合成テストを実行します。

CI も新規環境と同じ順にこの 3 タスクを実行します。
[workflow](../.github/workflows/protection.yml) では mise 本体の版を固定し、
Python、Node.js、Terraform の版はローカルと同じ `.mise/config.toml` から取得します。
検査に使わない Wrangler などは CI にインストールしません。

## 3. 非公開の承認専用 App と 1Password を準備する

既存の専用 App がある場合は再作成せず、以下の設定と保管済みの値を確認します。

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

登録時は `<subdomain>` を既存の共通名に置き換え、公開後に実際のホスト名と照合します。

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

App ID と installation ID は `.mise/config.local.toml` の `protection_app` と
`protection_installation` にだけ記入します。どちらも先頭に 0 のない正の十進整数を
引用符で囲み、GitHub の表示と照合します。Terraform はこの 2 件を非秘密の
`APP_ID` と `INSTALLATION_ID` として Worker に渡します。
ローカル設定には秘密鍵の保管庫と Document 名、Webhook secret と policy の
フィールド参照も記入します。App の Webhook は無効のままにします。

### 旧 policy で配備済みの場合

1. 新規実行と Webhook を止めます。旧版で Queue の処理と再試行が終わり、
   GitHub に保留中の要求がなく、D1 に未解決の queued、checking、sending がないことを確認します。
   結果不明のものは[監査手順](#監査復旧撤回)で照合し、未確定なら移行を中断します。
2. 旧版と対応する policy を復旧用に安全に保管します。ローカルの 2 件の ID を確認し、
   1Password の policy から `app` と `installation` を削除します。
   旧項目が残っていてもタスクはその 2 件を Terraform に渡さず、ローカル設定の ID を使います。
   `pilot.target` を例に合わせ、両方の enabled を false にして新しい version を付けます。
3. 手順 4 で Worker の新しい版と 2 件の binding を一緒に公開します。
   今回の切り替えに D1 のスキーマ変更はありません。公開版と binding の確認後、
   手順 5 で無効時の拒否から検証します。旧版に戻す場合も新規実行と Webhook を止め、
   旧版に対応する policy と組み合わせます。

旧版は POLICY だけをハッシュ化していました。新版では正規化した両 ID も含めるため、
同じ version でも旧版で受け付けた要求は承認されません。旧配送を再利用しないでください。
移行後は承認ルールを変更するときに version を更新します。接続 ID だけの変更でも
ダイジェストは変わるので、事前に同じ手順で処理待ちがないことを確認します。

## 4. 配備してから D1 のスキーマを準備する

```bash
mise run protection:plan
mise run protection:apply
mise run protection:migrate
```

1. `plan` と `apply` は毎回 1Password から API トークンと秘密を読みます。
   App の RSA 鍵を PKCS#8 に変換し、Webhook secret、policy の ID と有効化状態を検査します。
   鍵、Webhook secret、policy は子プロセスの環境経由で必須の sensitive 変数に渡します。
   API トークンは provider 認証用です。初回の版は probe と pilot を両方無効にします。
2. `plan` は対象と操作の要約だけを表示し、一時 plan を破棄します。事前にコード、
   1Password の参照先と設定変更をレビューしてください。初回は 5 資源の作成です。
   既存環境では認証情報を読む前に、local state の版と consumer がそれぞれ対象の Worker と Queue に属するか確認します。
   refresh 後に既存資源が消えている場合や ID が変わった場合は、再作成せずに停止します。
   既存の Worker 本体と consumer の更新は許可し、D1 と Queue 本体の変更は拒否します。
   4 資源とも削除と置換は禁止です。唯一の置換対象は変更のある Worker の版で、
   新しい版を先に作ります。固定版の [旧版の削除処理][delete] は API を呼びません。
3. `apply` は plan を再作成し、差分がなければ何もしません。変更時は対象と操作を確認し、
   端末で `apply` と入力します。[保存済み plan][apply] の一致を再確認して適用します。
   新しい版はこの時点で公開されます。別の deploy コマンドはありません。
   Webhook は無効のまま、版、公開 URL、binding、consumer を管理画面で確認します。
4. `migrate` は state の D1 ID と対象アカウントから一時設定を作ります。
   SQL をレビューし、端末で `migrate` と入力すると、Wrangler がリモート DB に
   [未適用の SQL][d1] だけを適用します。適用済みの変更は新しいファイルで行います。
   D1 のテーブルと Webhook URL を照合してから手順 5 に進みます。

再配備でも変更前に Webhook を止め、処理中の要求を確認します。版の公開と SQL 適用は
一括で取り消せません。失敗時は停止したまま配備履歴と state、DB の状況を確認します。
provider は秘密の実値を再取得できず、[state の値を利用][read] します。
手動変更後の no-op は、現在の配信版や秘密が正しいことの証明にはなりません。

## 5. 検証用ルールだけを接続する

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
   probe.enabled のみ true にして手順 4 の再配備と Webhook の再開を行います。
   許可された実行者が main で新規に起動し、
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

本番の `templates-sync-pilot` は凍結中です。[policy.example.json](policy.example.json) と
Worker は `pilot.target` に `yororaji/pr-title-action` を想定しています。
`pilot.enabled` は false のままにし、旧同期スクリプトは実行しません。
再開には対象、ソース、実行者、preflight、再実行防止と手動保護の別審査が必要です。

## 監査・復旧・撤回

- 担当者は実行中に [GitHub のステータス報告](https://docs.github.com/en/actions/how-tos/deploy/configure-and-manage-deployments/create-custom-protection-rules)
  と App の Recent Deliveries、Queue の失敗数、D1 を確認します。外部通知先はありません。
  D1 の管理画面で読み取り権限を使い、`checks` の run、deployment、delivery、SHA、
  版、理由、試行回数、時刻（Unix ミリ秒）を照合します。
  受信と検査の間に POLICY または接続 ID が変われば、版が同じでもダイジェストの不一致で拒否します。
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
[version]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/docs/resources/worker_version.md
[consumer]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/docs/resources/queue_consumer.md
[delete]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/internal/services/worker_version/resource.go#L421-L423
[read]: https://github.com/cloudflare/terraform-provider-cloudflare/blob/v5.30.0/internal/services/worker_version/resource.go#L398-L405
[apply]: https://developer.hashicorp.com/terraform/cli/commands/apply
