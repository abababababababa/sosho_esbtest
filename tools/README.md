# セットID注入ツール

ドングル + L + R の3台に共通ファームウェアを書き込み、同じセットIDを
注入して、セットごとに異なるESBアドレスで通信させるための手順とツール。

## 前提

- ファームウェアは `sosho_esb_set-id` ブランチの GitHub Actions
  アーティファクト `firmware` を展開したもの
  （sosho_dongle / sosho_L_* / sosho_R_* の UF2 が入っている）
- PC に Python 3 と pyserial

```sh
pip install pyserial
```

## 使い方

```sh
python provision_set_id.py --firmware-dir <firmwareフォルダ>
```

ロールごとに案内が出るので、対象デバイスをUSB接続し、UF2ブート
ローダーモード（リセットボタン2回押し等）に入れる。書き込み後に
CDCシェルへ自動接続して `esb set-id` を実行し、再起動後に
`esb show` で指紋と適用アドレスが期待値と一致するか検証する。

オプション:

- `--variant trackball` : L/R のトラックボール版を使う場合
- `--set-id <32桁hex>` : 既存セットIDを再注入（片側だけ交換したとき等）
- `--roles L` : 対象を絞る
- `--skip-flash` : 書き込みを省略してID注入だけ
- `derive <32桁hex>` : 導出アドレスの確認だけ

完了すると `sets.jsonl` にセットの記録が追記される。
**セットIDは事実上のペアリング資格情報**なので、このファイルは
公開リポジトリに入れないこと（.gitignore 済み）。

## 手動でやる場合

CDCシリアルポート（115200bps）に接続して:

```
esb show                  # 現在の状態
esb set-id <32桁hex>      # 注入（再起動で反映）
esb clear-id              # 消去（再起動でDTSアドレスに戻る）
```

3台すべてに同じIDを入れて再起動すれば、そのセット同士でだけ
接続する。未注入の個体は従来のDTS共通アドレスで動くので、
製品出荷時は conf の `CONFIG_ZMK_SPLIT_ESB_SET_ID_REQUIRE_PROVISIONED=y`
を有効化して、未注入個体が通信を始めないようにすること。

## トラブルシュート

- シェルポートが見つからない: ファームウェアにCDCシェルが入って
  いるか確認。ドングルはStudio用CDCとシェル用CDCの2本が出るため、
  ツールは `esb show` に応答する方を自動で選ぶ
- 再起動後に再接続できない: 手動でリセットして Enter
- IDを消したい: `esb clear-id` か settings_reset ファームウェアを
  書き込む（Settings領域ごと消える）
