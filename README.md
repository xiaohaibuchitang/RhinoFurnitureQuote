# Rhino 家具智能核价工作台 1.1.0

在 Rhino 8 里选中一套板式家具，插件按模型几何生成零件清单，推算五金、工艺和人工，模拟包装，估算重量及内外部含税出厂价。

**内部使用。** 本仓库包含核价模板 V3.7F24 的历史价格数据，请保持私有。历史价格、建议五金和模拟包装均须复核后再用于正式报价。

## 安装与启动

1. 在 GitHub 的 **Code** 菜单选择 **Download ZIP**，解压到本机可写目录，保留同一目录下的 Python 和 JSON 文件。
2. 在 Windows 版 Rhino 8 输入 `ScriptEditor`，打开 `RhinoFurnitureQuote.py`，选择 Python 3 并运行。
3. 如需快捷命令，打开 Rhino 选项中的「别名」，新建 `FQ110`。复制 [启动宏](启动宏.txt) 的内容，将其中的路径改为实际入口文件的绝对路径。
4. 首次试算请使用模型副本。保存核算结果会写入零件名称、属性及本次配置。升级前请备份已修改的价格库。

## 第一次核价

1. 选中完整产品，每块板一个闭合实体。保留装箱时必须一起移动的组合，排除参考线及展示道具。
2. 设置批量，选择「纯板自动核算」。在 BOM 核对板件类型、材料、开料尺寸、封边、五金和特殊工艺。单击零件可在模型中高亮。
3. 保存并核算，查看不同材料和厚度的利用率、运输外尺寸、重量及含税价格。在问题页补价或修改识别结果，保存后重新核算。
4. 原表缺价的项目需要补录或注明已包含的依据。缺少配件单重时仅显示已知重量，实际包装仍需试装和称重。

详见 [使用说明](使用说明_1.1.0.md)。

## 主要文件

| 文件 | 用途 |
| --- | --- |
| RhinoFurnitureQuote.py | Rhino 插件入口 |
| Cabinet090.py、BoardKit100.py、Surface110.py | 柜体与五金识别、生产补项、特殊工艺 |
| RhinoPackOptimizer.py | 保留组合的包装模拟 |
| FurnitureQuoteCore.py、QuotePolicy080.py | 按板厚排料、成本及报价规则 |
| FurnitureQuotePriceLibrary.json | 运行使用的可编辑历史价格库 |
| FurnitureCatalogIdentityMap.json、PricingRules090.json | 物料映射、五金及核价参考数据 |

文件名中的版本号表示模块引入时的版本，请保留这些文件。原始 Excel、独立整表快照和业务模型未纳入仓库。

## 离线测试

在仓库根目录用 Python 3.12 执行以下命令。测试使用随仓库提供的历史价格，不会修改生产模型。

```powershell
python -B -X utf8 -m unittest discover
python -B -X utf8 check_quote.py
python -B -X utf8 test_core.py
```

第一项覆盖计算与编辑规则，第二项检查五金、人工和生产补项，第三项运行示例核算。Rhino 的界面、几何识别和包装交互需在 Rhino 8 中单独验证。
