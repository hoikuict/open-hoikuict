# 手書き文書の描画エンジンと動作確認

描画には [Klecks の埋め込み版](https://github.com/bitbof/klecks/tree/b86ba7d0edb2c48ad21ca58aae4775fccf329632) を使用しています。[MIT ライセンス](../../static/handwriting/klecks/LICENSE) と、ライブラリやフォントの利用条件を表示する「設定 → ライセンス」を保持してください。業務アプリは `static/handwriting/klecks/` のビルド済みファイルを読み込みます。通常の起動に Node.js は不要です。

## 再ビルド

上流のコミット `b86ba7d0edb2c48ad21ca58aae4775fccf329632` の作業ツリーを別に用意し、このディレクトリの `integration.patch` をその直下にコピーします。確認時の Node.js は 24.18.0、npm は 11.16.0、Parcel は 2.16.4 です。上流の作業ツリーで次を実行します。

```sh
git apply --check integration.patch
git apply integration.patch
npm ci --ignore-scripts --no-audit --no-fund
npm run icon:build
npm run lang:build
npm exec --offline -- parcel build src/embed.ts --dist-dir ../dist-app --public-url . --no-source-maps --no-autoinstall
```

空の出力先を使い、`../dist-app` の生成物を一式で入れ替えます。ファイル名のハッシュが変わるので旧版と混在させないでください。アプリ側の `help.html` とライセンスを残します。

パッチは日本語表示、背景の保護、パレットの位置・開閉、画像のレイヤー追加、方眼の表示を切り替えたPNG出力を扱います。保存・提出・共有と認証は親画面およびサーバー側が担当します。

## 確認方法

リポジトリ直下で実行します。ブラウザー試験には Playwright と Chromium、pdfjs-dist を使用します。`HANDWRITING_PYTHON` で Python、`MOCK_CHROMIUM_BIN` で Chromium の実行ファイルを指定できます。

```sh
python -m pytest -q tests/test_handwriting.py test_handwriting_restore.py
node tools/test-handwriting-browser.cjs
node tools/test-handwriting-map-browser.cjs
```

ブラウザー試験は一時DBと架空の職員・画像・地図を使います。地理院タイルの実通信、iPad実機のペン操作、プリンターからの出力は別途確認します。
