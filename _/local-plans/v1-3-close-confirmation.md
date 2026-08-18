# v1.3 終了・記録停止確認保護

## 背景・目的

現在のメインウィンドウは、タイトルバーの閉じるボタンまたは `Alt+F4` を受けると直ちに終了し、記録ボタンを解除すると直ちに現在の記録を停止する。操作ミスによる監視・記録の中断を防ぐため、通常終了と手動記録停止に一段の確認を追加する。

期待する成果は、利用者が終了または記録停止を明示的に承認した場合だけ既存の安全な収尾処理を実行し、キャンセルした場合は接続、記録、波形表示を一切変更せず継続できる v1.3 Windows 版を提供することである。

## 現状整理

- GUI は PySide6 の `QMainWindow` で実装されている。
- `MainWindow.closeEvent()` は確認なしで波形タイマーを停止し、`GuiController.shutdown()` を呼び、イベントを受理している。
- `GuiController.shutdown()` はデータ源停止、記録終了と WAL の収尾をまとめて担当しているため、この責務は変更しない。
- `MainWindow._toggle_recording(False)` は確認なしで `GuiController.stop_recording()` を呼んでいる。
- リリース用の非対話煙試験は `--smoke-test` で 1.5 秒後に `window.close()` を呼ぶため、確認を常時表示すると試験が停止する。
- 現在のプロジェクト、EXE リソース、manifest のバージョンは `1.2.0` である。

## 設計

### ファイル構成

```text
E:\BatteryTest\bms_can_monitor\
├── _\local-plans\v1-3-close-confirmation.md          # 新規：実装・検証計画
├── README.md                                          # 変更：v1.3 機能案内
├── pyproject.toml                                     # 変更：1.3.0
├── docs\v1.3-close-confirmation.md                    # 新規：仕様と操作説明
├── packaging\version_info.txt                        # 変更：EXE 版情報 1.3.0
├── src\bms_can_monitor\__init__.py                   # 変更：パッケージ版 1.3.0
├── src\bms_can_monitor\gui\app.py                   # 変更：煙試験の非対話終了
├── src\bms_can_monitor\gui\main_window.py           # 変更：終了・記録停止確認とキャンセル処理
├── tests\test_gui_window.py                           # 変更：両確認の承認・拒否回帰試験
├── tests\test_release_verifier.py                     # 変更：v1.3 版情報・文書検証
├── tools\build_windows_release.ps1                   # 変更：v1.3 文書を同梱
├── tools\verify_windows_release.py                   # 変更：v1.3 文書を検証
└── tools\write_release_manifest.py                   # 変更：manifest 版 1.3.0
```

### 仕様

1. `MainWindow` に既定値 `True` の `confirm_on_close` 構築引数を追加する。
2. `closeEvent()` は通常起動時に「確認退出」ダイアログを表示し、`Yes` と `No` を提供し、既定ボタンを `No` にする。
3. `No` またはダイアログを閉じた場合は `event.ignore()` のみを実行する。波形タイマーと controller の状態を変更しない。
4. `Yes` の場合に限り、従来どおり波形タイマーを停止し、`controller.shutdown()` 後にイベントを受理する。
5. `--smoke-test` は `confirm_on_close=False` でウィンドウを作成し、無人のリリース検証を維持する。この引数は通常の CLI には公開しない。
6. 製品・パッケージ・EXE・release manifest の版を `1.3.0` に統一する。Git タグ名は将来のユーザー承認後に `v1.3` とする。
7. 記録中に利用者が記録ボタンを解除した場合、「確認停止記録」ダイアログにセッション番号とデータベースパスを表示し、既定ボタンを `No` にする。
8. 記録停止を拒否した場合は action の signal を遮断して選択状態を復元し、controller を呼ばない。承認した場合だけ既存の `stop_recording()` を呼ぶ。
9. アプリ終了時と記録エラー時は GUI の手動停止入口を通らないため、停止記録確認を重ねて表示しない。

## 受入基準

- 利用者がタイトルバーの閉じるボタンまたは `Alt+F4` を操作すると、既定選択が「No」の終了確認が一度表示される。
- 利用者が「No」を選ぶとウィンドウが残り、波形タイマーと CAN/記録状態が継続する。
- 利用者が「Yes」を選ぶと既存の `GuiController.shutdown()` が一度だけ実行され、アプリが終了する。
- 記録中に利用者が記録ボタンを解除すると、セッション番号と保存先を含む既定「No」の停止確認が表示される。
- 停止確認で「No」を選ぶと記録ボタンとセッションが継続し、「Yes」を選ぶと `stop_recording()` が一度だけ実行される。
- 開発者が GUI とリリース試験を実行すると、確認の承認・拒否、版情報、同梱文書、非対話煙試験が自動検証される。
- 利用者が v1.3 ZIP を展開すると、版情報 `1.3.0` の EXE と v1.3 説明文書を確認できる。

## 実装ステップ

### Phase 1: 終了・記録停止確認の実装

1. `MainWindow.__init__()` に `confirm_on_close` を追加してインスタンス状態として保持する。
2. `closeEvent()` の先頭で `QMessageBox.question()` を呼び、`No` ではイベントを拒否して即時 return する。
3. `Yes` または確認無効時のみ既存のタイマー停止・controller shutdown・イベント受理を実行する。
4. `create_application()` が `--smoke-test` 時だけ確認を無効にする。
5. `_toggle_recording(False)` で active な記録セッションの番号とパスを含む確認を表示する。
6. 停止拒否時は record action の選択状態を signal なしで復元し、停止承認時のみ controller を呼ぶ。
7. shutdown と記録エラーが手動停止確認を通らないことを維持する。

### Phase 2: 回帰試験

1. 既存 GUI 試験の後片付けでは `confirm_on_close=False` を指定し、対話待ちを避ける。
2. `No` 選択でイベントが拒否され、タイマーと shutdown 呼び出し回数が変化しない試験を追加する。
3. `Yes` 選択でイベントが受理され、タイマー停止と shutdown 一回を確認する試験を追加する。
4. `--smoke-test` が確認無効のウィンドウを作ることを検証する。
5. 記録停止の `No` で action が選択状態に戻り、controller が呼ばれず、セッション番号とパスが表示されることを検証する。
6. 記録停止の `Yes` で action が解除され、controller が一度だけ呼ばれることを検証する。

### Phase 3: v1.3 版情報・文書

1. Python package、`pyproject.toml`、Windows version resource、manifest を `1.3.0` に更新する。
2. README に終了確認保護を追記し、v1.3 の動作説明文書を作成する。
3. リリース作成・検証スクリプトに v1.3 文書を追加し、試験の期待値を更新する。

### Phase 4: 検証・パッケージ作成

1. `python -m pytest -p no:cacheprovider` を実行し、全試験が成功することを確認する。
2. `powershell -ExecutionPolicy Bypass -File tools\build_windows_release.ps1` で x64 パッケージを再構築する。
3. `python -B tools\verify_windows_release.py dist\BMS-CAN-Monitor --launch` を実行し、非対話 GUI 煙試験を確認する。
4. ZIP の SHA-256、EXE 版情報、manifest 版情報を報告する。

## 受入基準トレーサビリティ

| 受入基準 | 実現するタスク |
|----------|----------------|
| 終了操作で既定 No の確認を表示 | Phase 1-1, Phase 1-2, Phase 2-2 |
| No で監視・記録状態を維持 | Phase 1-2, Phase 2-2 |
| Yes で安全に一度だけ終了 | Phase 1-3, Phase 2-3 |
| 手動記録停止で既定 No の確認とセッション情報を表示 | Phase 1-5, Phase 2-5 |
| No で記録を継続し、Yes で一度だけ停止 | Phase 1-6, Phase 1-7, Phase 2-5, Phase 2-6 |
| 自動試験と煙試験が非対話で完了 | Phase 1-4, Phase 2-1, Phase 2-4, Phase 4-1, Phase 4-3 |
| v1.3 の版情報と文書を同梱 | Phase 3-1, Phase 3-2, Phase 3-3, Phase 4-2, Phase 4-4 |

## 並列実行戦略

Phase 1 完了後、GUI 回帰試験の追加と版情報・文書更新は独立して進められる。最終パッケージ作成は全コード・試験・文書の完了後に実行する。

## 検証方法

- `python -m pytest -p no:cacheprovider` の終了コードが 0 であること。
- GUI 単体試験で `QCloseEvent.isAccepted()`、波形タイマー状態、record action 状態、`GuiController.shutdown()` と `stop_recording()` の呼び出し回数を確認すること。
- `rg -n "1\\.2\\.0|1\\.3\\.0" pyproject.toml packaging src tests tools` で稼働中の版情報に旧版が残らないこと。
- リリース verifier が EXE、x64 ControlCAN.dll、DBC、v1.3 文書を検出し、`--launch` が終了コード 0 になること。
- ZIP と manifest の SHA-256 および版情報を読み取り、再現可能な配布物として報告すること。

## 将来の拡張

将来、設定画面を追加する場合は「終了時に確認する」を利用者設定として保存できる。ただし v1.3 では誤操作防止を優先し、通常起動時の確認を常時有効とする。

## 実行結果

- 2026-08-18：終了確認、手動記録停止確認、各キャンセル保持、承認時の単一収尾、非対話煙試験を実装した。
- 自動試験：`181 passed in 4.87s`。
- PyInstaller x64 ビルドと隔離 GUI 煙試験：成功。
- EXE FileVersion / ProductVersion：`1.3.0`。
- ZIP：`E:\BatteryTest\bms_can_monitor\dist\BMS-CAN-Monitor-windows-x64.zip`。
- ZIP サイズ：`67,911,680 bytes`。
- ZIP SHA-256：`87AFD4F73E7B27D4DF46E57B74994379A5A83CAB7A527C0961C88A132F22EEB2`。
- Git：変更は `feature/multi-bms-v1` の作業ツリーに保持し、ユーザーの明示依頼があるまで commit / push / tag は行わない。
