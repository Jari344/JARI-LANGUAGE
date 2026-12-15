# JARI 2.0 — Syntax Guide

Run: `python jari.py file.jari` · REPL: `python jari.py` · Blocks end with `end`. Comments start with `#`.

## v1 — Print, variables, input, loops
```
say "Hello"                 # print (also: print)
say "a", 1, true            # many values, space-separated
set name = "Jari"           # variable   (let = create local variable)
say "Hi {name}"             # {expr} inside strings is evaluated
input answer "Your name? "  # read keyboard into variable
repeat 3 ... end            # repeat N times
while cond ... end
for i in range(1, 6) ... end
break / continue
```
Old commands still work: `add a b result`, `sub a b result`.

## v2 — Math, conditions
```
+  -  *  /  //  %  **        # 10/4 = 2.5, 10//4 = 2, 2**3 = 8
x += 1   x -= 1   x *= 2   x /= 2
== != < > <= >=   and  or  not   (also && || !)
"a" in list    key in dict

if x > 5 then
  say "big"
elif x > 2
  say "medium"
else
  say "small"
end
```

## v3 — Functions
```
func add2(a, b = 10)        # default arguments
  return a + b
end
say add2(1), add2(1, 2)

set sq = func(x) return x * x end    # anonymous function
say map(sq, [1,2,3]), filter(func(x) return x > 1 end, [1,2,3])
```
`set x = ...` updates an existing variable (even a global one); `let x = ...` always makes a new local.

## v4 — Lists, dictionaries, modules
```
set l = [1, 2, 3]
l.push(4)  l.pop()  l.insert(0, 9)  l.remove(2)  l.sort()  l.reverse()
l.join(",")  l.contains(2)  l.index(3)  l.slice(1, 3)  l.length  l[0]  l[-1]
l[0] = 100

set d = {"name": "Jari", "age": 20}
d.city = "Mumbai"   d["x"] = 1   d.name
d.keys()  d.values()  d.items()  d.has("age")  d.get("z", 0)  d.remove("x")
for k, v in d ... end            # dict: key, value
for i, x in l ... end            # list: index, item

"Hello".upper()  .lower()  .trim()  .split(",")  .replace("a","b")
.startswith()  .endswith()  .contains()  .find()  .slice(a,b)  .chars()  .length

try
  throw "oops"                    # or any value
catch err
  say err
end
```
Built-in functions: `len str num int float bool type range abs min max sum round sorted reversed map filter ask exit`, plus `args` (command-line arguments).

Built-in modules (`use name`): `math` (sqrt pow floor ceil sin cos tan log log10 factorial gcd pi e), `random` (int float choice shuffle seed), `time` (now sleep date clock), `file` (read write append lines exists delete), `json` (parse stringify).

## v5 — Custom libraries and packages
```
use math                    # built-in module
use mathlib                 # mathlib.jari next to your script
use "tools/helpers.jari"    # by path
use utils.strings as s      # utils/strings.jari (dots = folders)
use shout                   # libs/shout.py  (native Python library)
```
A module exports everything not starting with `_`. Search order: project folder → `jari_packages/` → `libs/` → `~/.jari/packages/`.
A package is a folder with `main.jari`: `use mypkg` loads `mypkg/main.jari`.

Native Python library (`libs/shout.py`):
```python
def loud(text): return str(text).upper() + "!!!"
exports = {"loud": loud}
```
Install a library/package: `python jari.py install path/to/pkg` (add `--global` for all projects).

## v6 — Compiler and standalone executable
```
python jari.py compile app.jari        # -> app.jarc (pre-parsed, loads faster)
python jari.py app.jarc                # run compiled file
python jari.py build app.jari          # -> dist/app.pyz (+ dist/app.exe if PyInstaller installed)
pip install pyinstaller                # one time, for a real .exe with no Python needed
```
`build` embeds your program and every `.jari` file in its folder. Native `.py` libraries in `libs/` or `jari_packages/` are embedded too.
Only run `.jarc` files you trust (they are pickled).
