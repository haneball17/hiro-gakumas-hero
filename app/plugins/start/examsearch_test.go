package start

import (
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/common"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func modeIndex(id string) int {
	for i, m := range modes {
		if m.id == id {
			return i
		}
	}
	return -1
}

// 11-27：开局页按场次选快速 / 搜索；缺省照工具层原来的缺省，发起时总带 --exam-search。
func TestExamSearchDefaultsAndArgs(t *testing.T) {
	s := &state{mode: modeIndex("hajime")}
	s.pick.Chosen = common.IdolItem{ID: "i_card-x", Name: "某某"}
	a, _ := s.args()
	if got := strings.Join(a, " "); !strings.Contains(got, "--exam-search mid1,final,lesson") {
		t.Errorf("初缺省全搜：%q", got)
	}
	s.mode = modeIndex("nia")
	if a, _ := s.args(); !strings.Contains(strings.Join(a, " "), "--exam-search none") {
		t.Errorf("N.I.A 缺省都快速：%q", a)
	}
	s.mode, s.hifMain = modeIndex("hif"), 1
	s.search.set("hif-m", "r1", false)
	if a, _ := s.args(); !strings.Contains(strings.Join(a, " "), "--mode main --exam-search r2") {
		t.Errorf("本战只 R2 搜：%q", a)
	}
	s.resume = true // H.I.F 接着打：不知道是选拔还是本战，两组都带（选拔缺省不搜 + 本战这里只 R2）
	if a, _ := s.args(); !strings.Contains(strings.Join(a, " "), "--exam-search r2") {
		t.Errorf("H.I.F 接着打两组都带：%q", a)
	}
	s.search.set("hif-q", "q3", true)
	if a, _ := s.args(); !strings.Contains(strings.Join(a, " "), "--exam-search q3,r2") {
		t.Errorf("H.I.F 接着打两组都带：%q", a)
	}
	s.mode = modeIndex("hajime")
	if a, _ := s.args(); !strings.Contains(strings.Join(a, " "), "--command resume --exam-search") {
		t.Errorf("接着打也带：%q", a)
	}
	s.mode = modeIndex("daily")
	if a, _ := s.args(); strings.Contains(strings.Join(a, " "), "exam-search") {
		t.Errorf("日常不带：%q", a)
	}
}

func TestExamSearchRow(t *testing.T) {
	row, ok := examSearchRow("hajime", map[string]string{"exam-search": "final"})
	if !ok || row[1] != "搜索：最终考试；快速：中间考试、练习课" {
		t.Errorf("%v %q", ok, row)
	}
	row, _ = examSearchRow("hif", map[string]string{"exam-search": "none", "mode": "main"})
	if row[1] != "快速：本战 R1、本战 R2" {
		t.Errorf("%q", row)
	}
	row, _ = examSearchRow("hif", map[string]string{"exam-search": "q3,r2", "command": "resume", "mode": "qualify"})
	if row[1] != "搜索：选拔第 3 场、本战 R2；快速：选拔第 1 场、选拔第 2 场、本战 R1" {
		t.Errorf("接着打两组都写：%q", row)
	}
	if _, ok := examSearchRow("hajime", map[string]string{}); ok {
		t.Error("没带参数不写")
	}
}

// 点「搜索 / 快速」存进 HIRO_HOME/start-prefs.json，下次打开照旧。
func TestExamSearchRemembered(t *testing.T) {
	home := t.TempDir()
	h := plugintest.New(map[string]string{})
	h.HomeDir = home
	s := &state{mode: modeIndex("nia")}
	tt := ui.NewTester(func(c *ui.Context) { s.search.draw(c, h, []string{"nia"}) }, 600, 400)
	tt.Frame()
	if !tt.HasText("第 2 场试镜") {
		t.Fatalf("%q", tt.Texts())
	}
	s.search.set("nia", "final", true)
	s.search.save()
	b, err := os.ReadFile(filepath.Join(home, "start-prefs.json"))
	if err != nil || !strings.Contains(string(b), `"final": true`) {
		t.Fatalf("没存上：%v %s", err, b)
	}
	s2 := &state{}
	s2.search.load(h)
	if a := s2.search.args([]string{"nia"}); strings.Join(a, " ") != "--exam-search final" {
		t.Errorf("读回来 %q", a)
	}
}

// resumeViaChip：输入框上面的「开始培育」打开弹窗（11-30），选「接着游戏里正在进行的培育」再点「去选偶像卡」（12-10 起去开局页选偶像卡，不直接开）。
func resumeViaChip(t *testing.T, h *plugintest.Host) (*state, *ui.Tester) {
	t.Helper()
	s := &state{mode: 1} // 同 New()
	s.openProduce(h)
	if len(h.RunArgs_) != 0 {
		t.Fatalf("点快捷按钮不能直接开：%v", h.RunArgs_)
	}
	tt := ui.NewTester(func(c *ui.Context) { s.produceDialog(c, h) }, 900, 900)
	tt.Frame()
	pickAndStart(t, tt, "接着游戏里正在进行的培育", "去选偶像卡")
	if len(h.RunArgs_) != 0 {
		t.Fatalf("接着打要先去开局页选偶像卡，不能直接开：%v", h.RunArgs_)
	}
	return s, tt
}

// CodeRabbit #197：输入框上面的「接着打进行中的培育」也带开局页存的考试出牌（两组都带）。12-10 起在开局页选好偶像卡再开始。
func TestResumeChipCarriesExamSearch(t *testing.T) {
	h := plugintest.New(map[string]string{"run status": `{"recent":[{"id":"a","kind":"hif","started_at":100}]}`})
	h.HomeDir = t.TempDir()
	s, _ := resumeViaChip(t, h)
	s.pick.Chosen = common.IdolItem{ID: "i_card-x", Name: "某某"}
	a, _ := s.args()
	if got := strings.Join(a, " "); !strings.Contains(got, "--command resume --mode qualify --exam-search r1,r2") || !strings.Contains(got, "--idol i_card-x") {
		t.Errorf("参数 %q", got)
	}
}

// N88（11-29 Mac G2）：游戏里进行中的是 N.I.A，首页「继续当前培育」（11-30 起叫「开始培育」）却写死 hif、弹「继续 H.I.F」。按最近一局培育任务的模式续跑。
func TestResumeChipFollowsLastProduceKind(t *testing.T) {
	cases := []struct {
		name, status, want, blocked string // want = 去开局页选好的模式；空 = 不能开始，界面上要写 blocked 这句
	}{
		{"最近一局 N.I.A", `{"current":null,"recent":[` +
			`{"id":"a","kind":"hajime","started_at":100},{"id":"b","kind":"daily","started_at":300},{"id":"c","kind":"nia","started_at":200}]}`,
			"nia", ""},
		{"最近一局初", `{"current":null,"recent":[{"id":"a","kind":"hajime","started_at":100},{"id":"b","kind":"scan-memories","started_at":200}]}`,
			"hajime", ""},
		// #360 CodeRabbit：没有培育记录也不知道游戏里是哪种培育，不按缺省模式猜（原来猜 H.I.F，改「初」后照样会猜错）
		{"没有培育任务", `{"current":null,"recent":[{"id":"b","kind":"daily","started_at":200}]}`, "", "最近没有培育记录，不知道接哪种培育；去开局页选模式"},
		{"读不到状态", ``, "", "读不到最近几局，不知道接哪种培育；去开局页选模式"}, // #248 复审：读不到就不知道是哪种培育，不能接着打（原来按 H.I.F 续，N.I.A / 初进行中会用错模式）
	}
	for _, c := range cases {
		resp := map[string]string{}
		if c.status != "" {
			resp["run status"] = c.status
		}
		h := plugintest.New(resp)
		h.HomeDir = t.TempDir()
		s, tt := resumeViaChip(t, h)
		if c.want == "" {
			if h.Panel[0] != "" || !tt.HasText(c.blocked) {
				t.Errorf("%s：不能开始，要说为什么：%v %q", c.name, h.Panel, tt.Texts())
			}
			continue
		}
		if h.Panel[0] != "start" || modes[s.mode].id != c.want || !s.resume {
			t.Errorf("%s：要去开局页、模式 %s、勾好接着打：%v %s %v", c.name, c.want, h.Panel, modes[s.mode].id, s.resume)
		}
	}
}
