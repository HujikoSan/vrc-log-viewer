# Third-party notices

このリポジトリは第三者ライブラリのソースやバイナリを同梱しません。インストール時に次の直接依存が取得されます。

## Runtime dependencies

### PySide6

- Version range: `>=6.9,<7`
- Purpose: Qt 6 desktop GUI bindings
- Wheel license expression: `LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only`
- Project: https://doc.qt.io/qtforpython-6/

PySide6のインストールでは、`PySide6_Essentials`、`PySide6_Addons`、`shiboken6` も推移的に導入されます。これらのwheel metadataも同じSPDX license expressionを掲げています。Qtのcommercial licenseは別途契約により選択できる配布条件であり、上記のpublic wheel metadataとは分けて扱います。利用・再配布時は、実際に導入された各wheelのlicense filesも確認してください。

### Matplotlib

- Version range: `>=3.10,<4`
- Purpose: charts and PNG rendering
- License: Matplotlib License (PSF-based)
- Project and license: https://matplotlib.org/stable/project/license.html

## Build dependency

### setuptools

- Version range: `>=77`
- Purpose: Python package build backend
- License: MIT
- Project: https://github.com/pypa/setuptools

## Build and CI

GitHub Actionsでは `actions/checkout` と `actions/setup-python` を利用します。これらはアプリのruntimeへ同梱されません。

## Assets and sample data

第三者の画像、アイコン、フォント、実ログは同梱していません。`samples/` は公開版のためにゼロから作成した架空データです。

## Project license

第三者依存のlicenseは、このプロジェクト本体の利用許諾ではありません。本体licenseは未選択です。
