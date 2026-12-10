# CGTools for Unreal Engine 5.7

Git 仓库根目录为 `UE574`，用于管理 UE Python 工具和原生插件。

动作库支持在空白处框选，从条目拖出选中的 FBX，并导入鼠标释放处的 UE 内容浏览器目录。单击动作可快速预览，使用单行时间线播放、暂停或逐帧查看，右侧实时显示当前帧和总帧数。预览标题采用 `资产名 （中文名） / 动作名` 格式。
拖入支持多选及浮动内容浏览器，参数与骨架在 UE 原生导入窗口中选择。
此功能配套 CGToolsAssetBridge **1.3.5**，AssetsManager 仍为 **4.4.5**。

蓝图加载保留整分类行为，并递归补齐同源 Content 内的跨目录依赖；解析与文件差异检查按需在独立后台进程执行，依赖共用原有冲突/缺失选择。源库或插件缺项可选择【忽略继续加载】，结果保留缺项提示；加载完成自动在内容浏览器定位原选中蓝图。配套原生桥为 1.3.5，AssetsManager 继续为 4.4.5。

- [Python](Python/README.md)：AssetsManager、ShotsManager 和配套 Python 工具。
- [AssetsManager 4.4.5](Python/scripts/AssetsManagerForUE/README.md)：蓝图库支持“蓝图库 → TA → 原分类”的工程分组，保留原资源引用和加载路径；动作目录后台读取、分批填充，减少大动作库造成的资产选择等待；修复关闭重开后旧预览贴图回收崩溃；动作及前置资产共用冲突/缺失选择，补充加载完成弹窗并修正动作选中和 tooltip 文字；统一准备界面、文件夹样式及四页 64–400px 缩放，修复目录收起卡顿，使用说明按需打开后跟随组件切换。本轮调整统一沿用 4.4.5。
- [CGToolsPublisher](Plugins/Marketplace/CGToolsPublisher/README.md)：UE 资产发布插件，当前版本 **1.8.9**，支持同类型资产在同一窗口批量发布；骨骼网格体单选及批量发布默认不勾选 FBX，可手动开启。多选静态网格体只生成各模型自身名称的 FBX/Icon，配合 AssetsManager 的场景拼图和模型切换。支持特效双击空目录改名、取消覆盖时保留内容浏览器状态、目标目录树只读特效缩略图。四类发布均提供文件差异勾选及表头全选框，过滤缓存/临时文件，保留服务器独有文件，区分部分发布；特效只比较本次整理输出及依赖。批量结束收起进度条并按所选数量统计。自动显示修复配套 AssetRegistryRepair **1.0.2**。

2026-11-03 将原 `Python` 仓库扩大到本目录。保留原提交历史，通过一次普通提交将原路径归入 `Python/`，没有改写历史。查看旧 Python 文件历史时可使用 `git log --follow -- Python/文件路径`。

`Plugins/Marketplace` 下的以下 8 个配套插件纳入版本管理，包括源码、描述文件、配置、内容和运行资源，以及现有的 DLL 和模块清单：

- AssetRegistryRepair
- BlueprintComponentTools
- BlueprintScript
- CGToolsAssetBridge
- CGToolsFolderOrganizer
- CGToolsMayaBridge
- CGToolsPublisher
- SequencerEaseTools

其中 CGToolsPublisher 明确依赖 AssetRegistryRepair；其他插件提供资产管理、蓝图、Maya 通信、特效和 Sequencer 等配套功能。第三方插件保留各自的版权声明和许可证。

HoudiniNiagara 和 ExtContentBrowser 不纳入本仓库版本管理，其本地目录已加入 `.gitignore`，后续不随此仓库提交。需要使用时单独安装；Git 中排除它们不会删除本地安装文件。ExtContentBrowser 的本地安装暂时保留，后续另行清理。

仓库保留插件 `.uasset` 的 **Git LFS** 规则，供今后管理二进制内容使用。当前版本没有需要下载的 LFS 资产；查看早期提交、恢复其中的 LFS 内容时，需先安装 Git LFS，再在仓库根目录执行：

```shell
git lfs install --local
git lfs pull
```

DLL 和 `UnrealEditor.modules` 作为现有 UE 5.7.4 分发版本一同保存；修改 C++ 源码后，需要重新编译并同时更新它们。`Intermediate`、`Saved`、Python 缓存、PDB、临时日志等生成文件由 `.gitignore` 排除。

工作区上一级的 `Build` 保存本地构建、部署和服务器同步脚本，以及生成的编译包、隔离测试工程、测试结果、截图、同步收据和旧版备份。它位于 Git 仓库之外，生成物不随源码提交。插件的真正开发源码位于 `Plugins/Marketplace/<插件名>/Source`，不在测试工程或构建输出副本中。

共享分发路径为 `Y:\MCCTools\src\UE574`。同步服务器与 Git 提交是两项独立操作：前者更新同事安装器使用的完整已测试工具，后者记录开发版本。服务器同步后，同事仍需通过现有安装器更新并重启 UE。
