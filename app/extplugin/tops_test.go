package extplugin

import (
	"image/png"
	"os"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

func TestTopsPluginToggles(t *testing.T) {
	m := &Manager{Home: t.TempDir(), Reg: (&pluginRegistry{}).r()}
	m.Load()
	defer m.Close()
	if _, err := m.Install(filepath.Join("..", "..", "examples", "tops-advisor")); err != nil {
		t.Fatal(err)
	}
	if err := m.Approve("example-tops"); err != nil {
		t.Fatal(err)
	}
	h := plugintest.New(nil)
	p := m.TabPlugin()
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Scroll(c).Fill().Padding(16, 20).Children(func() { p.Page(c, h, "installed") })
	}, 840, 1100)
	tt.Frame()
	for _, page := range pluginRules.TopsPages {
		label := DecisionPoint{"produce_advisor", "tops", page}.Label()
		if !tt.HasText(label) {
			t.Fatalf("missing %s %v", label, tt.Texts())
		}
	}
	label := "育成 · TOPS · 选择课程"
	if err := tt.Click(label); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if owner, _ := m.DecisionOwner("produce_advisor", "tops", "TOPS_LESSON_SELECT"); owner != "example-tops" {
		t.Fatal(owner)
	}
	if owner, _ := m.DecisionOwner("produce_advisor", "tops", "TOPS_REWARD"); owner != "" {
		t.Fatal(owner)
	}
	if dir := os.Getenv("HIRO_PREVIEW_OUT"); dir != "" {
		f, err := os.Create(filepath.Join(dir, "tops-plugin.png"))
		if err != nil {
			t.Fatal(err)
		}
		defer f.Close()
		if err := png.Encode(f, tt.Image()); err != nil {
			t.Fatal(err)
		}
	}
	if err := tt.Click(label); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if owner, _ := m.DecisionOwner("produce_advisor", "tops", "TOPS_LESSON_SELECT"); owner != "" {
		t.Fatal(owner)
	}
}

func TestTopsPluginRequiresExplicitScope(t *testing.T) {
	old := []AdvisorDecl{{Kind: "produce_advisor"}}
	tops := []AdvisorDecl{{Kind: "produce_advisor", Modes: []string{"tops"}}}
	if advisorsCovered(old, tops) || advisorsCovered(tops, old) {
		t.Fatal("TOPS scope must be approved separately")
	}
}
