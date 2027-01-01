# 令和5年乳幼児身体発育調査の参考範囲

`growth-reference-r5.json` は職員の身長・体重グラフに重ねる **3〜97パーセンタイル（94％）** の公表値です。実測記録や個人情報を含みません。採用根拠・実装状態は `docs/spec-decisions.md` のSD-101を参照してください。

## 数値の出典

- 調査：[こども家庭庁「令和5年乳幼児身体発育調査」](https://www.cfa.go.jp/policies/boshihoken/r5-nyuuyoujityousa/)
- 詳細表：[厚生労働科学研究成果データベースのテクニカルレポート](https://mhlw-grants.niph.go.jp/system/files/report_pdf/202427029A-buntan1_0.pdf)、表8-1〜8-4、PDF21〜32ページ（冊子41〜52ページ）。令和5年調査の発育曲線を扱う令和6年度の研究報告です。
- PDF SHA-256：`0f65454096b73cf6c586eb25e1702c5d6a072cc3f649aed52c4dbbee39c50e96`
- 身長はcm、体重はkg。男女それぞれ身長111行、体重116行、合計454行。各行は `[基準月齢, P3, P97]`。

概要PDFの年齢階級の中央を結んだ確認モック用の近似値は、本実装では使用しません。公開済みの詳細表の値をそのまま使います。2026-12-06にpypdfで抽出し、別のpdfplumber抽出結果で全454行を照合しました。代表ページも描画確認済みです。

## 月齢・描画

- 基準月齢は報告の時間尺度に従う `経過日数 × 12 / 365.25`。詳細欄の「○歳○か月」は暦による年齢表示です。
- 公表点は1歳まで0.25か月刻み、その後は1か月刻み。体重の出生〜生後4日は日齢の実測分布も含みます。
- 身長の出生点は独立した1点。表で空欄の0.25・0.50か月を埋めず、次の公表点0.75か月までは補間しません。
- 身長は24か月で臥位から立位へ切り替わり、公表値に0.8cmの段差があります。独立した区間として描画し、段差を斜線でつなぎません。境界値は立位側を使います。
- 75か月より後、生年月日より前など、公表区間の外へ外挿しません。各区間内はP3/P97を直線補間します。LMS係数を使った連続曲線の再計算ではありません。
- 参考値のない日や性別・生年月日不足では参考帯を表示せず、実測記録と理由を表示します。基準ファイルが読めない場合も測定記録の閲覧・追加・訂正を妨げません。

データはアプリに同梱し、閲覧時に出典サイトへ問い合わせません。DB変更は不要です。配備する際はPython・テンプレート・JS・CSSとともに `reference_data/growth-reference-r5.json` を含めてください。

## 再生成・検証

保守用の抽出にだけ `pypdf` を使用します。アプリの実行依存は増やしていません。出典PDFを取得後、次で再生成できます。PDFのハッシュが変わった場合は自動で採用せず停止します。

```powershell
python tools/build_r5_growth_reference.py <取得したPDFのパス>
$env:PYTHON_DOTENV_DISABLED='1'
$env:HOIKUICT_ENV='test'
$env:HOIKUICT_DATABASE_URL='sqlite://'
$env:HOIKUICT_ENABLE_MOCK_AUTH='1'
venv/Scripts/python.exe -m pytest test_growth_reference.py test_child_health.py test_spec_changes_20260917.py -k 'Growth or health or Health' -q
```

`tools/health_growth_fixture.py` は架空データのメモリーDBで実際の健診ルート・テンプレートを表示する、ローカル検証専用サーバーです。`127.0.0.1:8247` 以外へ公開しないでください。今回のブラウザー検証コード・結果・画面画像は `.local-dev/growth-range-implementation-20261206/` に保持しています。
