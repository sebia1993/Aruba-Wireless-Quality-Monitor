from pathlib import Path
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1] / "awqm/static"


class ThemeToggleContractTests(unittest.TestCase):
    def test_accessible_local_switch_markup(self):
        html = (ROOT / "diagnostic.html").read_text(encoding="utf-8")
        self.assertRegex(html, r'id="theme-toggle"[^>]+role="switch"[^>]+aria-label="다크 모드"[^>]+aria-checked="true"')
        self.assertIn('id="theme-toggle-state"', html)

    @unittest.skipUnless(shutil.which("node"), "Node required")
    def test_toggles_effective_theme_and_preserves_system_preference(self):
        program = """
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const source=fs.readFileSync(process.argv[2],"utf8");
const start=source.indexOf("function effectiveTheme("),end=source.indexOf("function applyCollapse(");
assert.ok(start>=0 && end>start);
const toggle={setAttribute(k,v){this[k]=v},dataset:{}}, state={}, select={};
const nodes={"theme-toggle":toggle,"theme-toggle-state":state,"v15-display-theme":select};
const context=vm.createContext({$:key=>nodes[key],document:{documentElement:{dataset:{}}}, themeMode:"dark",
  themeOrder:["system","dark","light"],themeLabels:{system:"시스템",dark:"다크",light:"라이트"},themeMedia:{matches:true}});
vm.runInContext(source.slice(start,end),context);
const test=code=>vm.runInContext(code,context);
test('applyTheme("system")');
assert.equal(context.themeMode,"system");
assert.equal(test('nextExplicitTheme()'),"light");
assert.equal(toggle["aria-checked"],"true");
context.themeMedia.matches=false;
test('syncThemeSwitch()');
assert.equal(context.themeMode,"system");
assert.equal(select.value,"system");
assert.equal(test('nextExplicitTheme()'),"dark");
assert.equal(toggle["aria-checked"],"false");
test('applyTheme(nextExplicitTheme())');
assert.equal(context.themeMode,"dark");
assert.equal(select.value,"dark");
assert.equal(state.textContent,"테마: 다크");
context.themeMedia=null;
test('applyTheme("system")');
assert.equal(test('nextExplicitTheme()'),"light");
"""
        check = subprocess.run(["node", "-", str(ROOT / "diagnostic.js")],
                               input=program, encoding="utf-8", capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr)
