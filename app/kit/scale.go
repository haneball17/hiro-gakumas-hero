package kit

// 字号档和间距档（11-30 界面美化：kit 之外不再写数字字号 / 间距，统一从这里取）。
// 相邻两档用在一起时差 ≥ 1.25 倍（标题对正文、正文对说明），中间档只给同级微调。

// 字号档（FBody / FSmall / FNote / FTag 见 tokens.go）。
const (
	FMicro   float32 = 10.5 // 角标、计数（只用于粗体短词）
	FLabel   float32 = 11.5 // 小节标题、键值的键
	FLead    float32 = 15   // 卡片标题、列表主文字
	FHead    float32 = 17   // 大卡标题
	FTitle   float32 = 21   // 页面标题、首页问候
	FDisplay float32 = 26   // 首页状态大字
)

// 间距档：4 的倍数为主，2 / 6 只给紧凑行内（图标和字、标签内边距）。
const (
	S0 float32 = 2
	S1 float32 = 4
	S2 float32 = 6
	S3 float32 = 8
	S4 float32 = 12
	S5 float32 = 16
	S6 float32 = 20
	S7 float32 = 24
	S8 float32 = 32
	S9 float32 = 40
)

// 图标尺寸（ui.Icon 的 FontSize）：行内小图标、按钮里的图标、提示块的图标。
const (
	IconS float32 = 13
	IconM float32 = 16
	IconL float32 = 20
)
