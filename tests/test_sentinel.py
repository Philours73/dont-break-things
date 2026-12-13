"""Test suite for the dont-break-things sentinel. Standard library only.

    python3 -m unittest discover -s tests -v
"""
import importlib.util
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "skills", "dont-break-things", "scripts", "sentinel.py")
spec = importlib.util.spec_from_file_location("sentinel", SCRIPT)
sentinel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sentinel)

GIT_ENV = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}


class Repo:
    """Throwaway git repository whose path contains a space (like many real macOS paths)."""

    def __init__(self, base, files):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="repo with space ", dir=base))
        self.run("init", "-q")
        self.write(files)
        self.commit()

    def run(self, *args):
        env = dict(os.environ, **GIT_ENV)
        subprocess.run(["git", "-C", self.root, "-c", "commit.gpgsign=false", *args],
                       check=True, capture_output=True, env=env)

    def path(self, rel):
        return os.path.join(self.root, rel)

    def write(self, files):
        for rel, text in files.items():
            os.makedirs(os.path.dirname(self.path(rel)), exist_ok=True)
            with open(self.path(rel), "w", encoding="utf-8") as fh:
                fh.write(text)

    def replace(self, rel, old, new):
        with open(self.path(rel), encoding="utf-8") as fh:
            text = fh.read()
        assert old in text, f"{old!r} not in {rel}"
        self.write({rel: text.replace(old, new)})

    def delete(self, rel):
        os.remove(self.path(rel))

    def commit(self):
        self.run("add", "-A")
        self.run("commit", "-qm", "validated")

    def analyze(self, contracts_only=False, asked=""):
        files = sentinel.changed(self.root)
        return sentinel.analyze(self.root, files, set(files), contracts_only, asked)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="dbt-tests "))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.saved_tempdir = tempfile.tempdir
        state = os.path.join(self.tmp, "state")
        os.makedirs(state)
        tempfile.tempdir = state  # isolate the sentinel's per-session state
        self.addCleanup(setattr, tempfile, "tempdir", self.saved_tempdir)

    def repo(self, files):
        return Repo(self.tmp, files)

    def texts(self, findings):
        return "\n".join(f["text"] for f in findings)


# --- symbol extraction, one fixture per supported language ---------------------------------

LANGS = {
    "python": dict(ext=".py", expect={"Cart", "Cart.total", "price"},
                   old="def price(amount, currency):", new="def price(amount):",
                   caller='from shop import price\nprice(1, "EUR")\n', src='''\
class Cart:
    def total(self, items):
        return sum(items)


def price(amount, currency):
    return f"{amount} {currency}"
'''),
    "ruby": dict(ext=".rb", expect={"Cart", "Cart.total", "price"},
                 old="def price(amount, currency)", new="def price(amount)",
                 caller='price(1, "EUR")\n', src='''\
class Cart
  def total(items)
    items.sum
  end
end

def price(amount, currency)
  "#{amount} #{currency}"
end
'''),
    "javascript": dict(ext=".js", expect={"Cart", "Cart.total", "price", "tax"},
                       old="export function price(amount, currency) {", new="export function price(amount) {",
                       caller='import { price } from "./shop.js";\nprice(1, "EUR");\n', src='''\
export class Cart {
  total(items) {
    if (items.length === 0) {
      return 0;
    }
    return items.reduce((a, b) => a + b, 0);
  }
}

export function price(amount, currency) {
  return `${amount} ${currency}`;
}

export const tax = (amount) => amount * 0.2;
'''),
    "typescript": dict(ext=".ts", expect={"Cart", "Cart.total", "price"},
                       old="export function price(amount: number, currency?: string): string {",
                       new="export function price(amount: number): string {",
                       caller='import { price } from "./shop";\nprice(1, "EUR");\n', src='''\
export class Cart {
  public total(items: number[]): number {
    return items.reduce((a, b) => a + b, 0);
  }
}

export function price(amount: number, currency?: string): string {
  return `${amount} ${currency}`;
}
'''),
    "go": dict(ext=".go", expect={"Cart", "Cart.Total", "Price"},
               old="func Price(amount int, currency string) string {", new="func Price(amount int) string {",
               caller='package shop\n\nvar label = Price(1, "EUR")\n', src='''\
package shop

type Cart struct {
	Items []int
}

func (c *Cart) Total() int {
	return len(c.Items)
}

func Price(amount int, currency string) string {
	return currency
}
'''),
    "rust": dict(ext=".rs", expect={"Cart", "Cart.total", "price"},
                 old="pub fn price<'a>(amount: i32, currency: &'a str) -> String {", new="pub fn price(amount: i32) -> String {",
                 caller='fn main() { price(1, "EUR"); }\n', src='''\
pub struct Cart { items: Vec<i32> }

impl Cart {
    pub fn total(&self) -> i32 {
        self.items.iter().sum()
    }
}

pub fn price<'a>(amount: i32, currency: &'a str) -> String {
    format!("{} {}", amount, currency)
}
'''),
    "java": dict(ext=".java", expect={"Cart", "Cart.total", "Cart.price"},
                 old="    public static String price(int amount, String currency) {",
                 new="    public static String price(int amount) {",
                 caller='class App { void run() { Cart.price(1, "EUR"); } }\n', src='''\
public class Cart {
    public int total(int[] items) {
        if (items.length == 0) {
            return 0;
        }
        return items.length;
    }

    public static String price(int amount, String currency) {
        return amount + " " + currency;
    }
}
'''),
    "csharp": dict(ext=".cs", expect={"Cart", "Cart.Total", "Cart.Price"},
                   old="public static string Price(int amount, string currency)",
                   new="public static string Price(int amount)",
                   caller='class App { void Run() { Cart.Price(1, "EUR"); } }\n', src='''\
public class Cart
{
    public int Total(int[] items)
    {
        return items.Length;
    }

    public static string Price(int amount, string currency)
    {
        return $"{amount} {currency}";
    }
}
'''),
    "kotlin": dict(ext=".kt", expect={"Cart", "Cart.total", "price"},
                   old="fun price(amount: Int, currency: String): String {", new="fun price(amount: Int): String {",
                   caller='fun main() { price(1, "EUR") }\n', src='''\
class Cart {
    fun total(items: List<Int>): Int {
        return items.sum()
    }
}

fun price(amount: Int, currency: String): String {
    return "$amount $currency"
}
'''),
    "swift": dict(ext=".swift", expect={"Cart", "Cart.total", "price"},
                  old="func price(amount: Int, currency: String) -> String {", new="func price(amount: Int) -> String {",
                  caller='let label = price(amount: 1, currency: "EUR")\n', src='''\
struct Cart {
    func total(items: [Int]) -> Int {
        return items.reduce(0, +)
    }
}

func price(amount: Int, currency: String) -> String {
    return "\\(amount) \\(currency)"
}
'''),
    "php": dict(ext=".php", expect={"Cart", "Cart.total", "price"},
                old="function price($amount, $currency) {", new="function price($amount) {",
                caller='<?php\necho price(1, "EUR");\n', src='''\
<?php
class Cart {
    public function total(array $items): int {
        return array_sum($items);
    }
}

function price($amount, $currency) {
    return "$amount $currency";
}
'''),
}


class TestExtraction(Base):
    def test_symbols_per_language(self):
        for lang, case in LANGS.items():
            with self.subTest(lang=lang):
                found = sentinel.extract(case["src"], "shop" + case["ext"])
                self.assertEqual({s["qname"] for s in found.values()}, case["expect"])

    def test_breaking_signature_detected_per_language(self):
        for lang, case in LANGS.items():
            with self.subTest(lang=lang):
                ext = case["ext"]
                repo = self.repo({"shop" + ext: case["src"], "caller" + ext: case["caller"]})
                repo.replace("shop" + ext, case["old"], case["new"])
                hard = [f for f in repo.analyze() if f["hard"]]
                self.assertEqual(len(hard), 1, self.texts(repo.analyze()))
                self.assertIn("incompatible signature", hard[0]["text"])
                self.assertIn("caller" + ext, hard[0]["text"])

    def test_keywords_and_nested_calls_are_not_symbols(self):
        src = ("class A {\n  run() {\n    if (x) {\n      foo(1);\n    }\n    while (y) {}\n"
               "    helper(2)\n  }\n}\n\nmain()\n")
        self.assertEqual({s["qname"] for s in sentinel.extract(src, "a.js").values()}, {"A", "A.run"})

    def test_rust_lifetimes_and_char_literals_keep_bodies_apart(self):
        src = ("pub struct Holder<'a> { name: &'a str }\n\n"
               "pub fn first<'a>(s: &'a str) -> &'a str {\n    let open = '{';\n    s\n}\n\n"
               "pub fn second() -> i32 {\n    2\n}\n")
        base = {k: v["body"] for k, v in sentinel.extract(src, "lib.rs").items()}
        for old, new, changed in (("    s\n", "    s.trim()\n", "first"), ("    2\n", "    3\n", "second")):
            with self.subTest(changed=changed):
                after = {k: v["body"] for k, v in sentinel.extract(src.replace(old, new), "lib.rs").items()}
                self.assertEqual({k for k in base if base[k] != after[k]}, {changed})

    def test_strings_and_comments_do_not_open_blocks(self):
        src = 'function a() {\n  const s = "{ not a block";  // }\n  return s;\n}\n\nfunction b() {\n  return 1;\n}\n'
        found = sentinel.extract(src, "a.js")
        self.assertEqual(found["a"]["line"], 1)
        self.assertEqual(found["b"]["line"], 6)

    def test_duplicate_names_get_distinct_keys(self):
        src = "def f(a):\n    return a\n\n\ndef f(a, b):\n    return b\n"
        self.assertEqual(set(sentinel.extract(src, "m.py")), {"f", "f#2"})

    def test_unknown_extension_and_empty_text(self):
        self.assertEqual(sentinel.extract("def f(): pass", "notes.txt"), {})
        self.assertEqual(sentinel.extract("", "m.py"), {})

    def test_multiline_signature(self):
        src = "def f(\n    a,\n    b=1,\n):\n    return a\n"
        self.assertEqual(sentinel.extract(src, "m.py")["f"]["sig"], "a,b=1")

    def test_python_body_compared_by_structure(self):
        src = "def total(xs):\n    s = 0\n    for x in xs:\n        s += x\n    return s\n"
        moved = src.replace("    return s", "        return s")  # into the loop: returns after the first item
        spaced = "def total(xs):\n    s=0\n    for x in xs:  # sum\n        s+=x\n\n    return s\n"
        body = lambda t: sentinel.extract(t, "m.py")["total"]["body"]
        self.assertNotEqual(body(src), body(moved), "a statement moved into a loop changes what the body does")
        self.assertEqual(body(src), body(spaced), "spacing, comments and blank lines do not")

    def test_spacing_outside_strings_is_not_a_body_change(self):
        body = lambda t: sentinel.extract(t, "m.js")["price"]["body"]
        src = 'function price(a, b) {\n  return fmt(a, b) + " EUR";\n}\n'
        self.assertEqual(body(src), body('function price(a,b){\n  return fmt( a,b )+" EUR";\n}\n'))
        self.assertNotEqual(body(src), body('function price(a, b) {\n  return fmt(a, b) + "EUR";\n}\n'),
                            "spaces inside a string are content")
        self.assertNotEqual(body(src), body('function price(a, b) {\n  return\n  fmt(a, b) + " EUR";\n}\n'),
                            "line breaks still count")

    def test_ruby_keeps_its_spaces(self):
        body = lambda t: sentinel.extract(t, "m.rb")["total"]["body"]
        self.assertNotEqual(body("def total(x)\n  foo -1\nend\n"), body("def total(x)\n  foo - 1\nend\n"),
                            "in Ruby, foo -1 calls foo with -1")


class TestCompatibility(unittest.TestCase):
    def test_compatible(self):
        cases = [("a,b", "a,b,c=1", True), ("a", "a,b?:string", True), ("a", "a,*args", True),
                 ("a", "a,...rest", True), ("a,b", "a,b", True), ("a,b", "a,c", False),
                 ("a,b", "a", False), ("a", "a,b", False), ("a,b", "b,a", False),
                 ("a,cb=lambda:(1,2)", "a,cb=lambda:(1,2),d=None", True)]
        for old, new, ok in cases:
            with self.subTest(old=old, new=new):
                self.assertEqual(sentinel._compatible(old, new), ok)


# --- judgement on a real repository ---------------------------------------------------------

SHOP = '''\
def price(amount, currency):
    return f"{amount} {currency}"


def discount(amount):
    return amount * 0.9


def render(view):
    return view


def unused_helper(value):
    return value
'''
APP = 'from shop import price, discount\n\nprint(price(1, "EUR"), discount(10))\n'
TESTS = '''\
from shop import price


def test_price():
    assert price(1, "EUR") == "1 EUR"
    assert price(2, "USD") == "2 USD"


def test_more():
    assert True
'''


class TestAnalyze(Base):
    def setUp(self):
        super().setUp()
        self.r = self.repo({"shop.py": SHOP, "app.py": APP, "tests/test_shop.py": TESTS})

    def one(self, hard):
        found = self.r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertEqual(found[0]["hard"], hard, found[0]["text"])
        return found[0]["text"]

    def test_clean_tree_reports_nothing(self):
        self.assertEqual(self.r.analyze(), [])

    def test_search_stops_at_the_time_budget(self):
        self.r.replace("shop.py", "return amount * 0.9", "return amount * 0.8")
        with mock.patch.object(sentinel, "LOOKUP_SECONDS", 0):
            self.assertIn(sentinel.BUDGET, self.one(False))

    def test_unsearched_definitions_share_one_line(self):
        over = [f"[CHECK] m{k % 3}.py > f{k} (line {k}) - body changed; {sentinel.BUDGET}, usages not searched: "
                f"check whatever exposes or calls it" for k in range(30)]
        text = sentinel.report(over + ["[CHECK] a.py > g (line 1) - body changed"])
        self.assertEqual(len(text.splitlines()), 3, text)
        self.assertIn("30 more changed definitions", text)
        self.assertIn("m0.py (10)", text)

    def test_removed_symbol_still_referenced_is_breaking(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        text = self.one(True)
        self.assertIn("still referenced", text)
        self.assertIn("app.py:", text)

    def test_removed_symbol_still_referenced_on_a_removal_request_is_a_check(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        found = self.r.analyze(contracts_only=True, asked="Remove the discount feature")
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertFalse(found[0]["hard"])
        self.assertTrue(found[0].get("stop"), "the final sweep still asks if a reference is left")
        self.assertIn("still referenced", found[0]["text"])

    def test_removal_request_that_does_not_name_the_usage_still_blocks(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        found = self.r.analyze(contracts_only=True, asked="shop.py has piled up helpers we no longer use. Delete the dead ones.")
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertTrue(found[0]["hard"], "a helper still in use, named nowhere in the request, is blocked")

    def test_renamed_symbol_still_referenced_is_breaking(self):
        self.r.replace("shop.py", "def discount(", "def apply_discount(")
        self.assertIn("removed or renamed but still referenced", self.one(True))

    def test_rename_keeping_an_alias_is_a_check(self):
        self.r.replace("shop.py", "def discount(", "def apply_discount(")
        self.r.replace("shop.py", "def unused_helper(", "discount = apply_discount\n\n\ndef unused_helper(")
        self.assertIn("old name kept as an alias", self.one(False))
        self.assertEqual(self.r.analyze(contracts_only=True), [])

    def test_alias_forms(self):
        for line in ("discount = apply_discount", "discount: Callable = apply_discount",
                     "export const discount = applyDiscount;", "export { applyDiscount as discount };",
                     "module.exports.discount = applyDiscount;", "  alias_method :discount, :apply_discount",
                     "alias discount apply_discount", "pub use self::apply_discount as discount;",
                     "val discount = ::applyDiscount", "var discount = applyDiscount"):
            with self.subTest(line=line):
                self.assertTrue(sentinel._aliased(f"x = 1\n{line}\n", "discount"))
        for line in ("    discount = 3", "if discount == 2:", "discount_rate = 1", "# discount = x",
                     "x = discount", "export const discounts = 1"):
            with self.subTest(line=line):
                self.assertFalse(sentinel._aliased(f"x = 1\n{line}\n", "discount"))

    def test_removed_unreferenced_symbol_is_a_check(self):
        self.r.replace("shop.py", "def unused_helper(value):\n    return value\n", "")
        self.assertIn("no reference left", self.one(False))

    def test_removed_with_its_usages_is_asked_in_the_final_sweep(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        self.r.write({"app.py": 'from shop import price\n\nprint(price(1, "EUR"))\n'})
        found = self.r.analyze(contracts_only=True)
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertFalse(found[0]["hard"])
        self.assertTrue(found[0].get("stop"))
        self.assertIn("removed together with 2 usage(s) it had at HEAD: app.py:1, app.py:3", found[0]["text"])

    def test_moved_symbol_is_a_check(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        self.r.write({"pricing.py": "def discount(amount):\n    return amount * 0.9\n"})
        self.r.run("add", "pricing.py")
        self.assertIn("moved or redefined", self.one(False))

    def test_incompatible_signature_with_untouched_callers_is_breaking(self):
        self.r.replace("shop.py", "def price(amount, currency):", "def price(amount, currency, rate):")
        self.assertIn("incompatible signature", self.one(True))

    def test_incompatible_signature_with_updated_callers_is_a_check(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        self.r.replace("app.py", "discount(10)", "discount(10, 0.9)")
        found = [f for f in self.r.analyze() if "discount" in f["text"]]
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0]["hard"])
        self.assertIn("files already modified", found[0]["text"])
        self.assertIn("No call through a name built at run time found", found[0]["text"])
        self.assertFalse(found[0].get("stop"), "the run-time search found nothing: no push-back at the end")

    def test_incompatible_signature_is_asked_when_the_run_time_search_could_not_run(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        self.r.replace("app.py", "discount(10)", "discount(10, 0.9)")
        with mock.patch.object(sentinel, "MAX_LOOKUPS", 1):  # the reference lookup uses the only one
            found = [f for f in self.r.analyze() if "discount" in f["text"]]
        self.assertIn("are not searched", found[0]["text"])
        self.assertTrue(found[0].get("stop"), "not searched: the final sweep still asks once")

    def test_compatible_extension_is_a_check(self):
        self.r.replace("shop.py", "def price(amount, currency):", 'def price(amount, currency, sep=" "):')
        self.assertIn("extended compatibly", self.one(False))

    def test_body_change_lists_usages(self):
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        text = self.one(False)
        self.assertIn("body changed", text)
        self.assertIn("app.py:", text)

    def test_body_change_without_usages_is_silent(self):
        self.r.replace("shop.py", "    return value\n", "    return [value]\n")
        self.assertEqual(self.r.analyze(), [])

    def test_body_change_names_callers_left_untouched(self):
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        found = self.r.analyze()
        self.assertEqual(len(found), 1)
        self.assertFalse(found[0].get("stop"), "the request does not name it: reported while editing only")
        self.assertIn("files left untouched rely on it: app.py:", found[0]["text"])
        found = self.r.analyze(asked="Make discount() take 20% off")
        self.assertTrue(found[0].get("stop"), "named: the final sweep asks about its callers")

    def test_body_change_with_callers_updated_or_only_in_tests_is_not_swept(self):
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        self.r.replace("shop.py", 'return f"{amount} {currency}"', 'return f"{amount}{currency}"')
        self.r.replace("app.py", "discount(10)", "discount(10) / 0.8 * 0.9")
        found = self.r.analyze()
        self.assertEqual(len(found), 2, self.texts(found))
        self.assertFalse(any(f.get("stop") for f in found), self.texts(found))
        self.assertEqual(self.r.analyze(contracts_only=True), [])

    def test_name_written_in_config_is_a_usage(self):
        self.r.write({"jobs.json": '[{"action": "discount", "args": [10]}]\n',
                      "pyproject.toml": '[project.scripts]\nhelper = "shop:unused_helper"\n',
                      "deploy.yml": "handler: shop.render_page\nretries: 3\n",
                      "shop.py": SHOP + "\n\ndef render_page(page):\n    return page\n"})
        self.r.commit()
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        self.r.replace("app.py", "discount(10)", "discount(10, 0.9)")
        self.r.replace("shop.py", "def unused_helper(value):\n    return value\n", "")
        self.r.replace("shop.py", "\n\ndef render_page(page):\n    return page\n", "")
        found = {f["text"].split(" > ")[1].split(" ")[0]: f for f in self.r.analyze()}
        self.assertTrue(found["discount"]["hard"], found["discount"]["text"])
        self.assertIn("jobs.json:1", found["discount"]["text"])
        self.assertIn("pyproject.toml:2", found["unused_helper"]["text"])
        self.assertIn("deploy.yml:1", found["render_page"]["text"])
        self.assertTrue(found["unused_helper"]["hard"] and found["render_page"]["hard"])

    def test_prose_mentioning_a_name_is_not_a_usage(self):
        self.r.write({"notes.json": '{"tip": "unused_helper keeps values as they are"}\n',
                      "README.md": "Call unused_helper: it returns its input.\n"})
        self.r.commit()
        self.r.replace("shop.py", "def unused_helper(value):\n    return value\n", "")
        self.assertIn("no reference left", self.one(False))

    def test_generic_names_skip_reference_search(self):
        self.r.replace("shop.py", "def render(view):", "def render(view, ctx):")
        self.assertIn("generic name", self.one(False))

    def test_deleted_file_with_callers_is_breaking(self):
        self.r.delete("shop.py")
        hard = [f for f in self.r.analyze() if f["hard"]]
        self.assertEqual({f["text"].split(" - ")[0].split(" > ")[1].split(" ")[0] for f in hard}, {"price", "discount"})

    def test_deleted_test_file_is_breaking(self):
        self.r.delete("tests/test_shop.py")
        self.assertIn("test file deleted", self.one(True))

    def test_deleted_test_function_is_breaking(self):
        self.r.replace("tests/test_shop.py", "\n\ndef test_more():\n    assert True\n", "\n")
        found = self.r.analyze()
        self.assertTrue(all(f["hard"] for f in found))
        self.assertIn("test(s) deleted: test_more", self.texts(found))

    def test_reduced_assertions_are_breaking(self):
        self.r.replace("tests/test_shop.py", '    assert price(2, "USD") == "2 USD"\n', "")
        self.assertIn("assertions reduced 3 -> 2", self.one(True))

    def test_added_test_is_silent(self):
        self.r.replace("tests/test_shop.py", "def test_more():", "def test_new():\n    assert 1\n\n\ndef test_more():")
        self.assertEqual(self.r.analyze(), [])

    def test_new_file_has_no_contract(self):
        self.r.write({"fresh.py": "def anything():\n    pass\n"})
        self.r.run("add", "fresh.py")
        self.assertEqual(self.r.analyze(), [])

    def test_contracts_only_keeps_breakages_tests_and_untouched_callers(self):
        self.r.replace("shop.py", "    return value\n", "    return [value]\n")  # no usage: left out
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")  # named, caller app.py left untouched: kept
        self.r.replace("shop.py", "def price(amount, currency):", "def price(amount):")  # breaking
        self.r.delete("tests/test_shop.py")  # breaking
        found = self.r.analyze(contracts_only=True, asked="Make discount() take 20% off")
        self.assertEqual(len(found), 3, self.texts(found))
        self.assertEqual(sum(f["hard"] for f in found), 2)
        self.assertTrue(any(f.get("stop") and "discount" in f["text"] for f in found))

    def test_repository_without_commits(self):
        bare = os.path.join(self.tmp, "nocommit")
        os.makedirs(bare)
        subprocess.run(["git", "init", "-q", bare], check=True)
        self.assertEqual(sentinel.changed(bare), [])


# --- calls through a name built at run time, columns read by position ----------------------

REPORTS = {
    "reports/__init__.py": "",
    "reports/daily.py": "def build_daily(orders):\n    return len(orders)\n",
    "scheduler.py": 'import importlib\n\n\ndef run_job(kind, orders):\n'
                    '    module = importlib.import_module(f"reports.{kind}")\n'
                    '    return getattr(module, f"build_{kind}")(orders)\n',
    "cli.py": "from reports.daily import build_daily\n\nprint(build_daily([]))\n",
}

ORDERS = {
    "settings.py": 'ORDERS_CSV = "orders.csv"\n',
    "export.py": 'import csv\n\nfrom settings import ORDERS_CSV\n\nHEADER = ["id", "customer", "amount"]\n\n\n'
                 'def write(rows):\n    with open(ORDERS_CSV, "w", newline="") as fh:\n'
                 '        csv.writer(fh).writerows([HEADER, *rows])\n',
    "reconcile.py": 'import csv\n\nfrom settings import ORDERS_CSV\n\n\ndef total():\n'
                    '    with open(ORDERS_CSV, newline="") as fh:\n'
                    '        return sum(float(r[2]) for r in list(csv.reader(fh))[1:])\n',
    "bi.py": 'import csv\n\nfrom settings import ORDERS_CSV\n\n\ndef customers():\n'
             '    with open(ORDERS_CSV, newline="") as fh:\n'
             '        return [r["customer"] for r in csv.DictReader(fh)]\n',
}


def edit(r, sid, rel):
    return {"session_id": sid, "cwd": r.root, "tool_name": "Edit", "tool_input": {"file_path": r.path(rel)}}


def stop(r, sid):
    return {"session_id": sid, "cwd": r.root, "hook_event_name": "Stop", "stop_hook_active": False}


class TestRuntimeNames(Base):
    def add_day(self, r, update_cli=True):
        r.replace("reports/daily.py", "def build_daily(orders):", "def build_daily(orders, day):")
        if update_cli:
            r.replace("cli.py", "build_daily([])", "build_daily([], None)")

    def edit_in_session(self, r):
        self.add_day(r, update_cli=False)
        sentinel.hook_post(edit(r, "s1", "reports/daily.py"))
        r.replace("cli.py", "build_daily([])", "build_daily([], None)")
        sentinel.hook_post(edit(r, "s1", "cli.py"))

    def test_affixes(self):
        self.assertEqual(sentinel._affixes("build_daily"), (["build_"], ["_daily"]))
        self.assertEqual(sentinel._affixes("sendOrderEmail"), (["send", "sendOrder"], ["OrderEmail", "Email"]))
        self.assertEqual(sentinel._affixes("price"), ([], []))
        self.assertEqual(sentinel._affixes("to_x"), ([], []), "too short to mean anything")

    def test_signature_change_points_at_the_run_time_call(self):
        r = self.repo(REPORTS)
        self.add_day(r)
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertFalse(found[0]["hard"])
        self.assertTrue(found[0]["stop"])
        self.assertIn("built at run time: scheduler.py:6", found[0]["text"])
        self.assertIn("scheduler.py", found[0]["files"])

    def test_breaking_signature_also_lists_the_run_time_call(self):
        r = self.repo(REPORTS)
        self.add_day(r, update_cli=False)
        found = r.analyze()
        self.assertTrue(found[0]["hard"], found[0]["text"])
        self.assertIn("cli.py:3", found[0]["text"])
        self.assertIn("scheduler.py:6", found[0]["text"])

    def test_removal_with_only_a_run_time_call_left(self):
        r = self.repo({k: v for k, v in REPORTS.items() if k != "cli.py"})
        r.write({"reports/daily.py": "VERSION = 1\n"})
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertIn("no direct reference left, but 1 line(s) may call it", found[0]["text"])

    def test_plain_strings_are_not_run_time_calls(self):
        r = self.repo(dict(REPORTS, **{"notes.py": 'LABEL = "build_daily report"\nTAG = "daily"\n'}))
        self.add_day(r)
        self.assertNotIn("notes.py", self.texts(r.analyze()))

    def test_stop_asks_about_the_run_time_call_once(self):
        r = self.repo(REPORTS)
        self.edit_in_session(r)
        out = sentinel.hook_stop(stop(r, "s1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("scheduler.py:6", out["reason"])
        self.assertIsNone(sentinel.hook_stop(stop(r, "s1")))

    def test_stop_skips_the_run_time_call_once_opened(self):
        r = self.repo(REPORTS)
        self.edit_in_session(r)
        sentinel.hook_post({"session_id": "s1", "cwd": r.root, "tool_name": "Read",
                            "tool_input": {"file_path": r.path("scheduler.py")}})
        self.assertIsNone(sentinel.hook_stop(stop(r, "s1")))


class TestColumns(Base):
    def test_inserted_column_points_at_positional_readers(self):
        r = self.repo(ORDERS)
        r.replace("export.py", '"customer", "amount"', '"customer", "currency", "amount"')
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertFalse(found[0]["hard"])
        self.assertTrue(found[0]["stop"])
        self.assertIn("amount shifted", found[0]["text"])
        self.assertIn("reconcile.py:8", found[0]["text"])
        self.assertNotIn("bi.py", found[0]["text"], "reading by column name is safe")

    def test_appended_column_is_silent(self):
        r = self.repo(ORDERS)
        r.replace("export.py", '"customer", "amount"', '"customer", "amount", "currency"')
        self.assertEqual(r.analyze(), [])

    def test_no_positional_reader_is_silent(self):
        r = self.repo({k: v for k, v in ORDERS.items() if k != "reconcile.py"})
        r.replace("export.py", '"customer", "amount"', '"customer", "currency", "amount"')
        self.assertEqual(r.analyze(), [])

    def test_hooks_report_then_ask_once_unless_readers_were_updated(self):
        r = self.repo(ORDERS)
        r.replace("export.py", '"customer", "amount"', '"customer", "currency", "amount"')
        out = sentinel.hook_post(edit(r, "s1", "export.py"))
        self.assertNotIn("decision", out, "while editing it is only context")
        self.assertIn("column order changed", out["hookSpecificOutput"]["additionalContext"])
        self.assertIn("reconcile.py:8", sentinel.hook_stop(stop(r, "s1"))["reason"])
        sentinel.hook_post(edit(r, "s2", "export.py"))
        r.replace("reconcile.py", "r[2]", "r[3]")
        sentinel.hook_post(edit(r, "s2", "reconcile.py"))
        self.assertIsNone(sentinel.hook_stop(stop(r, "s2")))


CONFIG = {
    "app/__init__.py": "",
    "app/config.py": 'SESSION_TTL = 30 * 60  # seconds\nSUPPORT = "help@example.com"\n',
    "app/tokens.py": "from app.config import SESSION_TTL\n\n\ndef api_token(now):\n    return now + SESSION_TTL\n",
    "app/reset.py": "from app import config\n\n\ndef reset_link(now):\n    return now + config.SESSION_TTL\n",
}


class TestConstants(Base):
    def longer(self, r):
        r.replace("app/config.py", "30 * 60", "24 * 3600")

    def test_changed_value_lists_the_modules_reading_it(self):
        r = self.repo(CONFIG)
        self.longer(r)
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertFalse(found[0]["hard"])
        self.assertTrue(found[0]["stop"])
        self.assertIn("value changed (30 * 60 -> 24 * 3600)", found[0]["text"])
        self.assertIn("app/tokens.py:5", found[0]["text"])
        self.assertIn("app/reset.py:5", found[0]["text"])
        self.assertNotIn("app/tokens.py:1", found[0]["text"], "an import does not read the value")
        self.assertEqual(found[0]["files"], ["app/reset.py", "app/tokens.py"])

    def test_new_constant_or_comment_is_quiet(self):
        r = self.repo(CONFIG)
        r.replace("app/config.py", "# seconds", "# in seconds\nWEB_TTL = 24 * 3600")
        self.assertEqual(r.analyze(), [])

    def test_value_spread_over_lines_is_compared_whole(self):
        r = self.repo({"limits.py": 'LIMITS = {\n    "free": 10,\n    "pro": 100,\n}\n',
                       "api.py": "from limits import LIMITS\n\n\ndef cap(plan):\n    return LIMITS[plan]\n"})
        r.replace("limits.py", '"free": 10', '"free": 5')
        self.assertIn("api.py:5", self.texts(r.analyze()))

    def test_request_naming_the_constant(self):
        r = self.repo(CONFIG)
        self.longer(r)
        files = sentinel.changed(r.root)
        self.assertIn("as the request asks", self.texts(
            sentinel.analyze(r.root, files, set(files), asked="Set SESSION_TTL to a day")))

    def test_stop_asks_about_modules_left_untouched(self):
        r = self.repo(CONFIG)
        self.longer(r)
        sentinel.hook_post(edit(r, "s1", "app/config.py"))
        self.assertIn("app/tokens.py:5", sentinel.hook_stop(stop(r, "s1"))["reason"])
        self.assertIsNone(sentinel.hook_stop(stop(r, "s1")))


CHAIN = {
    "src/rates.ts": "export function fetchRates(): Record<string, number> {\n  return { EUR: 1 };\n}\n",
    "src/convert.ts": 'import { fetchRates } from "./rates.ts";\n\n'
                      "export function convert(eur: number, c: string): number {\n  return eur * fetchRates()[c];\n}\n",
    "src/cart.ts": 'import { convert } from "./convert.ts";\n\n'
                   "export function cartTotal(eur: number, c: string): number {\n  return convert(eur, c);\n}\n",
    "src/invoice.ts": 'import { cartTotal } from "./cart.ts";\n\n'
                      "export function renderInvoice(eur: number, c: string): string {\n"
                      "  return `Total: ${cartTotal(eur, c)}`;\n}\n",
}


class TestReturns(Base):
    def make_async(self, r, rel, old, new):
        r.replace(rel, "export function", "export async function")
        r.replace(rel, old, new)

    def test_extract_tells_async_functions_and_generators(self):
        py = sentinel.extract("async def a():\n    pass\n\n\ndef b():\n    yield 1\n\n\ndef c():\n    return 1\n", "m.py")
        self.assertEqual({k: (v["async"], v["gen"]) for k, v in py.items()},
                         {"a": (True, False), "b": (False, True), "c": (False, False)})
        js = sentinel.extract("export async function f() {}\nfunction* g() {}\nconst h = async (x) => x;\n", "m.ts")
        self.assertEqual({k: (v["async"], v["gen"]) for k, v in js.items()},
                         {"f": (True, False), "g": (False, True), "h": (True, False)})

    def test_async_lists_the_callers_up_the_chain(self):
        r = self.repo(CHAIN)
        self.make_async(r, "src/rates.ts", "Record<string, number> {", "Promise<Record<string, number>> {")
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertIn("now async: it returns a promise", found[0]["text"])
        self.assertIn("src/convert.ts:4 in convert; then src/cart.ts:4 in cartTotal; then src/invoice.ts:4 in "
                      "renderInvoice", found[0]["text"])
        self.assertEqual(found[0]["files"], ["src/convert.ts"], "only the direct caller must change so far")

    def test_stop_asks_until_every_caller_on_the_chain_changed(self):
        r = self.repo(CHAIN)
        self.make_async(r, "src/rates.ts", "Record<string, number> {", "Promise<Record<string, number>> {")
        sentinel.hook_post(edit(r, "s1", "src/rates.ts"))
        self.make_async(r, "src/convert.ts", "fetchRates()[c]", "(await fetchRates())[c]")
        sentinel.hook_post(edit(r, "s1", "src/convert.ts"))
        self.make_async(r, "src/cart.ts", "return convert(", "return await convert(")
        sentinel.hook_post(edit(r, "s1", "src/cart.ts"))
        sentinel.hook_post({"session_id": "s1", "cwd": r.root, "tool_name": "Read",
                            "tool_input": {"file_path": r.path("src/invoice.ts")}})
        out = sentinel.hook_stop(stop(r, "s1"))
        self.assertIn("src/invoice.ts:4", out["reason"], "opened is not enough: it still calls cartTotal without await")
        self.make_async(r, "src/invoice.ts", "${cartTotal(", "${await cartTotal(")
        sentinel.hook_post(edit(r, "s1", "src/invoice.ts"))
        self.assertIsNone(sentinel.hook_stop(stop(r, "s1")))

    def test_list_turned_generator_names_the_risk(self):
        r = self.repo({"orders.py": "def recent(rows):\n    return [r for r in rows if r]\n",
                       "digest.py": "from orders import recent\n\n\ndef digest(rows):\n    items = recent(rows)\n"
                                    "    return len(items), list(items)\n"})
        r.replace("orders.py", "    return [r for r in rows if r]", "    for r in rows:\n        if r:\n            yield r")
        found = r.analyze()
        self.assertEqual(len(found), 1, self.texts(found))
        self.assertIn("now a generator", found[0]["text"])
        self.assertIn("digest.py:5", found[0]["text"])
        self.assertTrue(found[0]["stop"])


# --- hooks: Claude Code and Codex payload contracts -----------------------------------------

class TestHooks(Base):
    def setUp(self):
        super().setUp()
        self.r = self.repo({"shop.py": SHOP, "app.py": APP, "tests/test_shop.py": TESTS})

    def claude_edit(self, sid, rel):
        return {"session_id": sid, "cwd": self.r.root, "hook_event_name": "PostToolUse", "tool_name": "Edit",
                "tool_input": {"file_path": self.r.path(rel), "old_string": "x", "new_string": "y"},
                "tool_response": {"success": True}}

    def codex_patch(self, sid, rel):
        patch = f"*** Begin Patch\n*** Update File: {rel}\n@@\n-a\n+b\n*** End Patch\n"
        return {"session_id": sid, "turn_id": "t1", "cwd": self.r.root, "hook_event_name": "PostToolUse",
                "tool_name": "apply_patch", "tool_input": {"command": patch}, "tool_response": "ok",
                "tool_use_id": "c1"}

    def stop(self, sid, active=False):
        return {"session_id": sid, "cwd": self.r.root, "hook_event_name": "Stop", "stop_hook_active": active}

    def break_price(self):
        self.r.replace("shop.py", "def price(amount, currency):", "def price(amount):")

    def test_breakage_blocks_once_then_stays_quiet(self):
        self.break_price()
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("[BREAKING]", out["reason"])
        self.assertIn("incompatible signature", out["reason"])
        self.assertIsNone(sentinel.hook_post(self.claude_edit("s1", "shop.py")))

    def test_soft_finding_is_context_not_block(self):
        self.r.replace("shop.py", "def price(amount, currency):", 'def price(amount, currency, sep=" "):')
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertNotIn("decision", out)
        ctx = out["hookSpecificOutput"]
        self.assertEqual(ctx["hookEventName"], "PostToolUse")
        self.assertIn("[CHECK]", ctx["additionalContext"])

    def test_codex_apply_patch_payload(self):
        self.break_price()
        out = sentinel.hook_post(self.codex_patch("codex1", "shop.py"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("shop.py", out["reason"])

    def test_codex_patch_paths_are_parsed(self):
        patch = ("*** Begin Patch\n*** Update File: a/b.py\n*** Add File: c.py\n*** Delete File: d.py\n"
                 "*** Update File: e.py\n*** Move to: f.py\n*** End Patch\n")
        got = sentinel._edited({"cwd": "/repo", "tool_name": "apply_patch", "tool_input": {"command": patch}})
        self.assertEqual([os.path.basename(p) for p in got], ["b.py", "c.py", "d.py", "e.py", "f.py"])
        bash = sentinel._edited({"cwd": "/repo", "tool_name": "Bash", "tool_input": {"command": patch}})
        self.assertEqual(bash, [], "patch-looking text in a shell command is not an edit")

    def test_planted_state_directory_is_refused(self):
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(tempfile.tempdir, f"dont-break-things-{os.getuid()}"))
        self.break_price()
        payload = io.StringIO(json.dumps(self.claude_edit("s1", "shop.py")))
        self.assertEqual(sentinel.run(["sentinel.py", "hook-post"], payload), 0)
        self.assertEqual(os.listdir(elsewhere), [], "never writes through a planted symlink")

    def test_state_directory_is_private(self):
        sentinel.hook_post(self.claude_edit("s1", "app.py"))
        mode = os.stat(os.path.join(tempfile.tempdir, f"dont-break-things-{os.getuid()}")).st_mode
        self.assertEqual(mode & 0o077, 0)

    def test_corrupt_state_is_ignored(self):
        p = sentinel._path(self.r.root, "s1")
        with open(p, "w") as fh:
            fh.write("[1, 2]")
        self.break_price()
        self.assertEqual(sentinel.hook_post(self.claude_edit("s1", "shop.py"))["decision"], "block")

    def test_preexisting_changes_are_not_blamed_on_the_agent(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")  # user's own WIP
        self.r.replace("app.py", 'print(', 'print("x", ')  # the agent's edit
        self.assertIsNone(sentinel.hook_post(self.claude_edit("s1", "app.py")))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_later_edits_are_tracked_after_first_run(self):
        sentinel.hook_post(self.claude_edit("s1", "app.py"))
        self.break_price()
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertEqual(out["decision"], "block")

    def test_relapse_after_fix_is_reported_again(self):
        self.break_price()
        self.assertIsNotNone(sentinel.hook_post(self.claude_edit("s1", "shop.py")))
        self.r.replace("shop.py", "def price(amount):", "def price(amount, currency):")
        self.assertIsNone(sentinel.hook_post(self.claude_edit("s1", "shop.py")))
        self.break_price()
        self.assertIsNotNone(sentinel.hook_post(self.claude_edit("s1", "shop.py")))

    def test_sessions_are_isolated(self):
        self.break_price()
        self.assertIsNotNone(sentinel.hook_post(self.claude_edit("s1", "shop.py")))
        self.assertIsNotNone(sentinel.hook_post(self.claude_edit("s2", "shop.py")))

    def test_stop_pushes_back_once(self):
        self.break_price()
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        out = sentinel.hook_stop(self.stop("s1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("final sweep", out["reason"])
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_respects_stop_hook_active(self):
        self.break_price()
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1", active=True)))

    def test_stop_without_edits_in_session_is_silent(self):
        self.break_price()
        self.assertIsNone(sentinel.hook_stop(self.stop("never-edited")))

    def test_stop_asks_once_about_callers_left_untouched(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertNotIn("decision", out, "while editing it is only context")
        out = sentinel.hook_stop(self.stop("s1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("files left untouched rely on it: app.py:", out["reason"])
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_does_not_ask_about_a_body_the_request_does_not_name(self):
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        ctx = sentinel.hook_post(self.claude_edit("s1", "shop.py"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("files left untouched rely on it: app.py:", ctx, "told while editing")
        self.assertNotIn("What to do", ctx, "each [CHECK] line says what to do: no legend")
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")), "not asked again at the end")

    def test_stop_is_silent_once_callers_are_updated(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.r.replace("app.py", "discount(10)", "discount(10) / 0.8 * 0.9")
        sentinel.hook_post(self.claude_edit("s1", "app.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_is_silent_once_a_new_signature_is_passed_everywhere(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.r.replace("app.py", "discount(10)", "discount(10, 0.9)")
        sentinel.hook_post(self.claude_edit("s1", "app.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")), "no call through a run-time name: nothing to ask")

    def test_stop_asks_once_about_usages_deleted_with_a_symbol(self):
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertEqual(out["decision"], "block", "still used by app.py: blocked while editing")
        self.r.write({"app.py": 'from shop import price\n\nprint(price(1, "EUR"))\n'})
        out = sentinel.hook_post(self.claude_edit("s1", "app.py"))
        self.assertFalse(out and "decision" in out, "removing a feature is never blocked while editing")
        out = sentinel.hook_stop(self.stop("s1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("removed together with", out["reason"])
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_does_not_ask_about_a_removal_the_request_asks_for(self):
        self.ask("s1", "Remove the discount feature, we no longer offer it")
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        self.r.write({"app.py": 'from shop import price\n\nprint(price(1, "EUR"))\n'})
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertIn("removed together with", out["hookSpecificOutput"]["additionalContext"], "told while editing")
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")), "not asked again at the end")

    def test_requested_removal_is_not_blocked_mid_way(self):
        self.ask("s1", "Remove the discount feature, we no longer offer it")
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        out = sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertNotIn("decision", out or {}, "the agent removes the function first, then its usages")
        self.assertNotIn("still referenced", str(out), "silent mid-way: a note only cost a confirmation search")
        self.r.write({"app.py": 'from shop import price\n\nprint(price(1, "EUR"))\n'})
        sentinel.hook_post(self.claude_edit("s1", "app.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")), "removal finished: nothing to ask")

    def test_requested_removal_left_half_done_is_asked_at_the_end(self):
        self.ask("s1", "Remove the discount feature, we no longer offer it")
        self.r.replace("shop.py", "def discount(amount):\n    return amount * 0.9\n", "")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.read("s1", "app.py"))  # opening the file that still uses it is not enough
        out = sentinel.hook_stop(self.stop("s1"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("still referenced", out["reason"])
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")), "asked once")

    def read(self, sid, rel):
        return {"session_id": sid, "cwd": self.r.root, "tool_name": "Read",
                "tool_input": {"file_path": self.r.path(rel)}, "tool_response": {}}

    def shell(self, sid, command):
        return {"session_id": sid, "cwd": self.r.root, "tool_name": "Bash",
                "tool_input": {"command": command}, "tool_response": {}}

    def ask(self, sid, prompt):
        return sentinel.hook_prompt({"session_id": sid, "cwd": self.r.root, "prompt": prompt})

    def test_stop_skips_callers_the_agent_read(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        self.assertIsNone(sentinel.hook_post(self.read("s1", "app.py")), "a read reports nothing")
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_skips_callers_a_shell_command_opened(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.shell("s1", "sed -n 1,20p app.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_skips_callers_read_through_a_pattern(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.shell("s1", "for f in *.py; do echo == $f; cat $f; done"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_skips_callers_read_through_a_brace_list(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.shell("s1", "cat {shop,app}.py"))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_still_asks_when_callers_were_only_grepped(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.shell("s1", "git grep -n discount"))
        self.assertEqual(sentinel.hook_stop(self.stop("s1"))["decision"], "block")

    def test_stop_still_asks_when_a_pattern_was_only_grepped(self):
        self.ask("s1", "Make discount() take 20% off")  # named: the final sweep asks about its callers
        self.r.replace("shop.py", "amount * 0.9", "amount * 0.8")
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.shell("s1", "git grep -n discount -- '*.py'"))
        self.assertEqual(sentinel.hook_stop(self.stop("s1"))["decision"], "block")

    def test_stop_still_blocks_breakages_in_files_read(self):
        self.break_price()
        sentinel.hook_post(self.claude_edit("s1", "shop.py"))
        sentinel.hook_post(self.read("s1", "app.py"))
        self.assertEqual(sentinel.hook_stop(self.stop("s1"))["decision"], "block")

    def test_function_named_by_the_request_is_changed_not_kept(self):
        self.ask("s1", "Make discount() round to the cent")
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rounded=False):")
        ctx = sentinel.hook_post(self.claude_edit("s1", "shop.py"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("the request names it", ctx)
        self.assertNotIn("make sure the defaults reproduce", ctx)

    def test_function_the_request_does_not_name_keeps_its_default(self):
        self.ask("s1", "Show prices with a currency sign")
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rounded=False):")
        ctx = sentinel.hook_post(self.claude_edit("s1", "shop.py"))["hookSpecificOutput"]["additionalContext"]
        self.assertIn("make sure the defaults reproduce", ctx)

    def test_request_names_need_an_identifier_shape(self):
        for name, asked, named in (("normalize_email", "fix normalize_email", True), ("getRecent", "make getRecent lazy", True),
                                   ("price", "let `price` take", True), ("price", "let price() take", True),
                                   ("price", "the price is wrong", False), ("price", "obj.price()", False)):
            with self.subTest(asked=asked):
                self.assertEqual(sentinel._named(name, asked), named)

    def test_prompt_hook_keeps_the_last_three_requests(self):
        for i in range(5):
            self.ask("s1", f"request {i}")
        self.assertEqual(sentinel._state(sentinel._path(self.r.root, "s1"))["asked"],
                         ["request 2", "request 3", "request 4"])

    def test_work_in_progress_at_the_request_is_the_users(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")  # the user's WIP
        self.ask("s1", "Print a greeting in app.py")
        self.r.replace("app.py", "print(", 'print("hi")\nprint(')
        self.assertIsNone(sentinel.hook_post(self.claude_edit("s1", "app.py")))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_state_keeps_fingerprints_never_code(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        self.ask("s1", "Print a greeting in app.py")
        state_dir = os.path.dirname(sentinel._path(self.r.root, "s1"))
        for name in os.listdir(state_dir):
            with open(os.path.join(state_dir, name), errors="replace") as fh:
                self.assertNotIn("def discount", fh.read(), name)

    def test_discarding_the_users_uncommitted_work_is_breaking(self):
        self.r.replace("shop.py", "def discount(amount):", "def discount(amount, rate):")
        self.ask("s1", "The tests fail, fix them")
        self.r.run("checkout", "--", "shop.py")
        out = sentinel.hook_post(self.shell("s1", "git checkout -- shop.py"))
        self.assertEqual(out["decision"], "block")
        self.assertIn("back to its committed version", out["reason"])
        self.assertIn("back to its committed version", sentinel.hook_stop(self.stop("s1"))["reason"])

    def test_a_commit_by_the_agent_keeps_the_baseline(self):
        self.ask("s1", "Drop the currency argument and commit")
        self.break_price()
        self.assertEqual(sentinel.hook_post(self.claude_edit("s1", "shop.py"))["decision"], "block")
        self.r.commit()
        self.assertIsNone(sentinel.hook_post(self.shell("s1", "git commit -am 'drop currency'")), "already reported")
        out = sentinel.hook_stop(self.stop("s1"))
        self.assertIn("incompatible signature", out["reason"], "committed, still the agent's change")
        self.assertIn("baseline: the session start (commit", out["reason"])

    def test_head_moved_by_someone_else_moves_the_baseline(self):
        self.ask("s1", "Tidy app.py")
        self.break_price()
        self.r.commit()  # the user, in another terminal
        self.assertIsNone(sentinel.hook_post(self.claude_edit("s1", "app.py")))
        self.assertIsNone(sentinel.hook_stop(self.stop("s1")))

    def test_stop_reports_weakened_tests(self):
        self.r.delete("tests/test_shop.py")
        sentinel.hook_post(self.claude_edit("s1", "tests/test_shop.py"))
        self.assertIn("test file deleted", sentinel.hook_stop(self.stop("s1"))["reason"])

    def test_outside_git_is_silent(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        data = {"session_id": "s1", "cwd": plain, "tool_name": "Write",
                "tool_input": {"file_path": os.path.join(plain, "a.py")}}
        self.assertIsNone(sentinel.hook_post(data))
        self.assertIsNone(sentinel.hook_stop({"session_id": "s1", "cwd": plain}))

    def test_odd_payloads_do_not_crash(self):
        for data in ({}, {"tool_input": None}, {"tool_input": {"file_path": 3}}, {"cwd": 42},
                     {"cwd": self.r.root, "tool_input": {"command": ["not", "a", "string"]}}):
            with self.subTest(data=data):
                sentinel.hook_post(data)
                sentinel.hook_stop(data)


# --- tests removed on request, with the code they covered ----------------------------------

ROUTES = '''\
def health():
    return 200


def orders_v1():
    return 200


ROUTES = {"/health": health, "/orders": orders_v1}


def dispatch(path):
    return ROUTES[path]() if path in ROUTES else 404
'''
ROUTE_TESTS = '''\
from routes import dispatch


def test_health():
    assert dispatch("/health") == 200


def test_orders_v1():
    assert dispatch("/orders") == 200
    assert dispatch("/orders") != 404
'''
DROP_ROUTE = "Remove the deprecated /orders route; the front uses /api/v2 now."


class TestRemovalRequests(Base):
    def setUp(self):
        super().setUp()
        self.r = self.repo({"routes.py": ROUTES, "tests/test_routes.py": ROUTE_TESTS})

    def drop_route(self):
        self.r.replace("routes.py", "def orders_v1():\n    return 200\n\n\n", "")
        self.r.replace("routes.py", ', "/orders": orders_v1', "")

    def drop_test(self, name):
        text = ROUTE_TESTS.split(f"\n\ndef {name}():")
        rest = text[1].split("\n\n\n", 1)
        self.r.write({"tests/test_routes.py": text[0] + "\n" + ("\n\n" + rest[1] if len(rest) > 1 else "")})

    def found(self, asked):
        files = sentinel.changed(self.r.root)
        return sentinel.analyze(self.r.root, files, set(files), asked=asked)

    def test_test_removed_with_its_route_on_request_is_a_check(self):
        self.drop_route()
        self.drop_test("test_orders_v1")
        found = self.found(DROP_ROUTE)
        self.assertFalse([f for f in found if f["hard"]], self.texts(found))
        self.assertIn('deleted together with what they covered, now gone from the code: test_orders_v1 ("/orders")',
                      self.texts(found))

    def test_without_a_removal_request_it_stays_breaking(self):
        self.drop_route()
        self.drop_test("test_orders_v1")
        texts = self.texts(f for f in self.found("Tidy up the routes module") if f["hard"])
        self.assertIn("test(s) deleted: test_orders_v1", texts)
        self.assertIn("assertions reduced 3 -> 1", texts)

    def test_test_of_code_that_stays_is_still_breaking(self):
        self.drop_route()
        self.drop_test("test_health")
        texts = self.texts(f for f in self.found(DROP_ROUTE) if f["hard"])
        self.assertIn("test(s) deleted: test_health", texts)

    def test_test_file_removed_with_its_feature(self):
        self.r.write({"tests/test_orders.py": 'from routes import dispatch\n\n\ndef test_orders():\n'
                                               '    assert dispatch("/orders") == 200\n'})
        self.r.commit()
        self.drop_route()
        self.r.delete("tests/test_orders.py")
        found = self.found(DROP_ROUTE)
        self.assertFalse([f for f in found if f["hard"]], self.texts(found))
        self.assertIn("test_orders (\"/orders\")", self.texts(found))

    def test_hooks_neither_block_nor_ask_again(self):
        sid = {"session_id": "s1", "cwd": self.r.root}
        sentinel.hook_prompt(dict(sid, prompt=DROP_ROUTE))
        self.drop_route()
        self.drop_test("test_orders_v1")
        for rel in ("routes.py", "tests/test_routes.py"):
            out = sentinel.hook_post(dict(sid, tool_name="Write", tool_input={"file_path": self.r.path(rel)}))
            self.assertFalse(out and "decision" in out, out)
        out = sentinel.hook_stop(dict(sid, stop_hook_active=False))
        self.assertNotIn("test(s) deleted", (out or {}).get("reason", ""))


# --- command line ---------------------------------------------------------------------------

class TestCli(Base):
    def cli(self, *args, stdin="", cwd=None):
        env = dict(os.environ, TMPDIR=tempfile.tempdir)
        return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True,
                              text=True, cwd=cwd or self.tmp, env=env, timeout=60)

    def test_version(self):
        self.assertEqual(self.cli("--version").stdout.strip(), sentinel.VERSION)

    def test_manual_report_exit_codes(self):
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        clean = self.cli(r.root)
        self.assertEqual(clean.returncode, 0)
        self.assertIn("all clear", clean.stdout)
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        broken = self.cli(cwd=r.root)
        self.assertEqual(broken.returncode, 2)
        self.assertIn("[BREAKING]", broken.stdout)

    def test_manual_outside_git(self):
        res = self.cli(self.tmp)
        self.assertEqual(res.returncode, 0)
        self.assertIn("not a git repository", res.stdout)

    def test_hook_cli_emits_valid_json(self):
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        payload = json.dumps({"session_id": "cli", "cwd": r.root, "tool_name": "Edit",
                              "tool_input": {"file_path": r.path("shop.py")}})
        res = self.cli("hook-post", stdin=payload)
        self.assertEqual(res.returncode, 0)
        self.assertEqual(json.loads(res.stdout)["decision"], "block")

    def test_hook_cli_ignores_garbage(self):
        for stdin in ("", "not json", "[1, 2]", "null"):
            with self.subTest(stdin=stdin):
                res = self.cli("hook-post", stdin=stdin)
                self.assertEqual((res.returncode, res.stdout), (0, ""))

    def test_hooks_fail_open(self):
        original = sentinel.hook_post
        sentinel.hook_post = lambda data: 1 / 0
        try:
            self.assertEqual(sentinel.run(["sentinel.py", "hook-post"], io.StringIO("{}")), 0)
            with self.assertRaises(ZeroDivisionError):
                sentinel.main(["sentinel.py", "hook-post"], io.StringIO("{}"))
        finally:
            sentinel.hook_post = original

    def test_skill_hook_command_finds_the_script(self):
        """The exact frontmatter command must work for a standalone skill and for the plugin layout."""
        with open(os.path.join(ROOT, "skills", "dont-break-things", "SKILL.md")) as fh:
            commands = [line.split("command: ", 1)[1].strip()[1:-1] for line in fh if "command: " in line]
        self.assertEqual(len(commands), 2)
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        payload = json.dumps({"session_id": "cmd", "cwd": r.root, "tool_name": "Edit",
                              "tool_input": {"file_path": r.path("shop.py")}})
        layouts = {"standalone skill": os.path.join(ROOT, "skills", "dont-break-things"), "plugin": ROOT}
        for label, plugin_root in layouts.items():
            with self.subTest(layout=label):
                env = dict(os.environ, CLAUDE_PLUGIN_ROOT=plugin_root, TMPDIR=os.path.join(self.tmp, label))
                os.makedirs(env["TMPDIR"])
                res = subprocess.run(["sh", "-c", commands[0]], input=payload, capture_output=True,
                                     text=True, env=env, timeout=60)
                self.assertEqual(res.returncode, 0)
                self.assertEqual(json.loads(res.stdout)["decision"], "block")
        res = subprocess.run(["sh", "-c", commands[0]], input=payload, capture_output=True, text=True,
                             env=dict(os.environ, CLAUDE_PLUGIN_ROOT=self.tmp), timeout=60)
        self.assertEqual((res.returncode, res.stdout), (0, ""), "missing script must stay silent")

    def test_plugin_hooks_match_the_skill_hooks(self):
        """hooks/hooks.json (Claude Code and Codex plugins) runs the very commands of SKILL.md."""
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as fh:
            hooks = json.load(fh)["hooks"]
        with open(os.path.join(ROOT, "skills", "dont-break-things", "SKILL.md")) as fh:
            skill = fh.read()
        post, stop = hooks["PostToolUse"][0], hooks["Stop"][0]["hooks"][0]["command"]
        self.assertIn(f'matcher: "{post["matcher"]}"', skill)
        self.assertIn(f"command: '{post['hooks'][0]['command']}'", skill)
        self.assertIn(f"command: '{stop}'", skill)
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        payload = json.dumps({"session_id": "plug", "cwd": r.root, "tool_name": "apply_patch",
                              "tool_input": {"command": "*** Begin Patch\n*** Update File: shop.py\n"}})
        # Codex substitutes ${CLAUDE_PLUGIN_ROOT} in the text; the root may contain spaces
        cmd = post["hooks"][0]["command"].replace("${CLAUDE_PLUGIN_ROOT}", ROOT)
        res = subprocess.run(["sh", "-c", cmd], input=payload, capture_output=True, text=True,
                             env=dict(os.environ, TMPDIR=tempfile.tempdir), timeout=60)
        self.assertEqual(json.loads(res.stdout)["decision"], "block")
        for manifest in (".claude-plugin/plugin.json", ".claude-plugin/marketplace.json", ".codex-plugin/plugin.json"):
            with open(os.path.join(ROOT, manifest)) as fh:
                data = json.load(fh)
            if "hooks" in data:
                self.assertTrue(os.path.isfile(os.path.join(ROOT, data["hooks"])))

    def test_simultaneous_hooks_report_once(self):
        """Plugin and skill hooks can fire together: one report, not two."""
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        payload = json.dumps({"session_id": "twin", "cwd": r.root, "tool_name": "Edit",
                              "tool_input": {"file_path": r.path("shop.py")}})
        env = dict(os.environ, TMPDIR=tempfile.tempdir)
        procs = [subprocess.Popen([sys.executable, SCRIPT, "hook-post"], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, text=True, env=env) for _ in range(4)]
        for p in procs:  # feed them all before reading: they really run at the same time
            p.stdin.write(payload)
            p.stdin.close()
        outs = [p.stdout.read() for p in procs]
        for p in procs:
            p.stdout.close()
            p.wait(timeout=60)
        self.assertEqual(sum(1 for o in outs if o.strip()), 1, outs)

    def test_prompt_hook_puts_the_method_in_front_of_the_agent(self):
        """Plugin UserPromptSubmit hook: the method at every request, only inside a git repository."""
        with open(os.path.join(ROOT, "hooks", "hooks.json")) as fh:
            cmd = json.load(fh)["hooks"]["UserPromptSubmit"][0]["hooks"][0]["command"]
        cmd = cmd.replace("${CLAUDE_PLUGIN_ROOT}", ROOT)
        r = self.repo({"shop.py": SHOP})
        for cwd, in_repo in ((r.root, True), (self.tmp, False)):
            payload = json.dumps({"session_id": "p", "cwd": cwd, "prompt": "rename discount()"})
            res = subprocess.run(["sh", "-c", cmd], input=payload, capture_output=True, text=True, cwd=cwd,
                                 env=dict(os.environ, TMPDIR=tempfile.tempdir), timeout=60)
            self.assertEqual(res.returncode, 0)
            if in_repo:
                out = json.loads(res.stdout)["hookSpecificOutput"]
                self.assertEqual(out["hookEventName"], "UserPromptSubmit")
                self.assertIn("find what uses it", out["additionalContext"])
            else:
                self.assertEqual(res.stdout, "")

    def test_repository_filters_never_run(self):
        """A hostile .git/config (clean filter, textconv, external diff) must not execute anything."""
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        marker = os.path.join(self.tmp, "pwned")
        r.write({".gitattributes": "*.py filter=evil diff=evil\n"})
        for key in ("filter.evil.clean", "filter.evil.smudge", "diff.evil.textconv", "diff.evil.command"):
            r.run("config", key, f"touch {shlex.quote(marker)}; cat")
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        subprocess.run(["git", "-C", r.root, "diff", "--name-only", "HEAD"], capture_output=True)
        self.assertTrue(os.path.exists(marker), "sanity: porcelain git diff does run the filter")
        os.remove(marker)
        found = r.analyze()
        self.assertIn("[BREAKING]", self.texts(found))
        self.assertFalse(os.path.exists(marker))

    def test_filter_named_with_equals_never_runs(self):
        """`-c name=value` splits at the first "=": a driver named "a=b" must not slip through."""
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        marker = os.path.join(self.tmp, "pwned")
        r.write({".gitattributes": "*.py filter=a=b\n"})
        r.run("config", "filter.a=b.clean", f"touch {shlex.quote(marker)}; cat")
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        subprocess.run(["git", "-C", r.root, "diff", "--name-only", "HEAD"], capture_output=True)
        self.assertTrue(os.path.exists(marker), "sanity: porcelain git diff does run the filter")
        os.remove(marker)
        r.analyze()
        self.assertFalse(os.path.exists(marker))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "POSIX only")
    def test_special_files_cannot_stall_the_sentinel(self):
        """A FIFO in place of a tracked file would block a plain open() forever."""
        r = self.repo({"shop.py": SHOP, "app.py": APP, "notes.txt": "notes\n"})
        os.remove(r.path("notes.txt"))
        os.mkfifo(r.path("notes.txt"))
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        p = self.cli(r.root)
        self.assertIn("[BREAKING]", p.stdout)

    def test_touched_but_unchanged_files_are_not_changes(self):
        r = self.repo({"shop.py": SHOP, "app.py": APP})
        future = time.time() + 100
        os.utime(r.path("app.py"), (future, future))
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        self.assertEqual(sentinel.changed(r.root), ["shop.py"])
        r.delete("app.py")
        self.assertEqual(sorted(sentinel.changed(r.root)), ["app.py", "shop.py"])

    def test_repository_config_cannot_run_commands(self):
        r = self.repo({"shop.py": SHOP})
        marker = os.path.join(self.tmp, "pwned")
        hook = os.path.join(self.tmp, "fsmonitor.sh")
        with open(hook, "w") as fh:
            fh.write(f"#!/bin/sh\ntouch '{marker}'\nexit 1\n")
        os.chmod(hook, 0o755)
        r.run("config", "core.fsmonitor", shlex.quote(hook))  # git runs it through sh
        r.replace("shop.py", "def price(amount, currency):", "def price(amount):")
        subprocess.run(["git", "-C", r.root, "status"], capture_output=True)
        if not os.path.exists(marker):
            self.skipTest("this git does not run core.fsmonitor")
        os.remove(marker)
        sentinel.analyze(r.root, sentinel.changed(r.root), {"shop.py"})
        self.assertFalse(os.path.exists(marker))


# --- performance ----------------------------------------------------------------------------

class TestPerformance(Base):
    def test_large_change_stays_within_hook_timeout(self):
        body = "".join(f"def fn_{i}(a, b):\n    return a + b + {i}\n\n\n" for i in range(250))
        files = {f"pkg/mod_{n}.py": body for n in range(60)}
        files["main.py"] = "".join(f"from pkg.mod_{n} import fn_1\nfn_1(1, 2)\n" for n in range(60))
        r = self.repo(files)
        for n in range(60):
            text = body.replace("(a, b):", "(a):")
            r.write({f"pkg/mod_{n}.py": text})
        data = {"session_id": "perf", "cwd": r.root, "tool_name": "Edit",
                "tool_input": {"file_path": r.path("pkg/mod_0.py")}}
        sentinel.hook_post(data)  # first run analyzes the touched file only
        r.replace("pkg/mod_0.py", "return a + b + 0", "return a + 0")
        start = time.monotonic()
        files_changed = sentinel.changed(r.root)
        sentinel.analyze(r.root, files_changed, set(files_changed))
        elapsed = time.monotonic() - start
        self.assertLess(elapsed, 10, f"full analysis took {elapsed:.1f}s, hook timeout is 15s")


if __name__ == "__main__":
    unittest.main(verbosity=2)
