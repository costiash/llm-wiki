"""The guard: what it refuses, what it asks about, and what it lets through."""

from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import run

from llm_wiki import guard, programs, shell
from llm_wiki.paths import Vault
from llm_wiki.state import Wiki

TOOL = ".llm-wiki/bin/llm-wiki"
STAGING = ".work/ops/op1/staging"

# {root} is the wiki, {around} the folder it is in; {around}/link leads to the wiki and {around}/rawlink to raw/.
REFUSED = r"""
rm raw/a.md
rm -rf ~/v/raw
rm -rf "$HOME/v/raw"
rm -rf ${HOME}/v/raw
rm -rf {around}/link/raw
rm {around}/rawlink/a.md
rm "raw"/'a.md'
\rm r\aw/a.md
rm $'\x72aw/a.md'
rm${IFS}raw/a.md
rm ./sub/../raw/a.md
perl -pi -e 's/a/b/' raw/a.md
cd raw; echo > x
cd raw && echo > x
cd raw && make
cd raw && python3 -c "open('x','w')"
(cd /tmp; ls); rm raw/a.md
cd /nonexistent; rm raw/a.md
cd /nonexistent || rm raw/a.md
! cd /nonexistent && rm raw/a.md
cd /tmp | rm raw/a.md
cd sub; cd -; rm raw/a.md
find raw -delete
find . -name '*.md' -delete
find raw -name '*.md' -exec rm {} \;
find raw -name '*.md' -exec rm {} +
find . -maxdepth 0 -fprint wiki/a.md
rm raw/{1..9}.md
find raw | xargs rm
ls raw/* | while read f; do rm "$f"; done
rm "$(ls raw/*)"
python3 -I -c "open('raw/a.md','w').write('x')"
python3 -c "import shutil; shutil.rmtree('{root}')"
python3 - <<'X' ⏎ open("wiki/a.md","w") ⏎ X
python3 -c "open('.work/ops/op1/staging/../op.json','w')"
python3 -c "open('.work/ops/op2/staging/x.md','w')"
python3 -c "open('.work/ops/op1/staging/x.md'); open('wiki/a.md','w')"
echo 'open("wiki/a.md","w")' | python3
node -e "require('fs').writeFileSync('wiki/a.md', '')"
echo x > wiki/a.md
echo x > ./wiki/index.md
echo x >> RAW/a.md
echo x &> wiki/a.md
echo x >| wiki/a.md
echo x 2> wiki/a.md
echo x > r*/a.md
echo x > {raw,/tmp}/a.md
rm {raw,/tmp}/a.md
rm ra[w]/a.md
D=raw; rm $D/a.md
D=ra; rm "${D}w/a.md"
export D=raw; rm $D/a.md
for f in raw/*; do rm $f; done
for d in sub raw; do rm $d/a.md; done
bash -c 'rm raw/a.md'
bash -lc "cd raw && touch y"
sh <<'X' ⏎ rm raw/a.md ⏎ X
echo 'rm raw/a.md' | sh
eval "rm raw/a.md"
eval rm raw/a.md
echo $(rm raw/a.md)
echo "$(rm raw/a.md)"
echo `rm raw/a.md`
echo "${X:-$(rm raw/a.md)}"
echo $((1 + $(rm raw/a.md)))
cat <(rm raw/a.md)
cat <<X ⏎ $(rm raw/a.md) ⏎ X
env -i rm raw/a.md
env A=b rm raw/a.md
sudo -u me rm raw/a.md
timeout -k 1 5 rm raw/a.md
nohup nice -n 5 rm raw/a.md
command rm raw/a.md
if true; then rm raw/a.md; fi
f() { rm raw/a.md; }; f
f() { rm $1; }; f raw/a.md
case x in x) rm raw/a.md;; esac
echo $(case x in x) rm raw/a.md;; esac)
while :; do rm raw/a.md; done
[[ a > b ]] && rm raw/a.md
(( 1 )) && rm raw/a.md
true & rm raw/a.md
echo a#b; rm raw/a.md
tee wiki/a.md < /dev/null
cp /tmp/x wiki/a.md
cp -t wiki /tmp/x
cp -l raw/a.md /tmp/h
mv wiki/a.md /tmp
ln raw/a.md /tmp/h
sed -i s/a/b/ wiki/a.md
sed -n 'w wiki/a.md' CHARTER.md
awk '{print > "wiki/a.md"}' /dev/null
sort -o wiki/a.md /dev/null
uniq CHARTER.md wiki/a.md
dd if=/dev/zero of=raw/a.md
truncate -s 0 raw/a.md
rsync -a --delete /tmp/x/ raw/
curl -o raw/a.md http://x
curl -oraw/a.md http://x
curl --output=raw/a.md http://x
tar xf /tmp/x.tar -C raw
lit parse raw/a.pdf -o raw/b.json
git log --output=wiki/a.md
git status && rm raw/a.md
mv ../notes /tmp/y
rm -rf ..
rm -rf .
rm -rf *
chmod -R u+w raw
rm .work/ops/op1/op.json
echo x > .work/ops/op1/source.txt
echo x > .work/x
echo x > .work/ops/op1/staging/../op.json
bash .work/ops/op1/staging/d.md
.work/ops/op1/staging/d.md
sed -i s/a/b/ CLAUDE.md
echo x > .claude/settings.local.json
rm .gitignore
echo x > "$(echo raw/a.md)"
alias x='rm raw/a.md'
rm "raw/a.md
echo )
echo $(ls
cp .work/ops/op1/staging/d.md "$(git rev-parse --show-toplevel)/notes/wiki/new.md"
rm "$(git rev-parse --show-toplevel)/notes/raw/a.md"
rm "$(some thing)/notes/raw/a.md"
rm -rf "$(pwd)/raw"
W="$(pwd)/wiki"; sed -i s/a/b/ "$W/a.md"
cp n.md "${PWD%/*}/notes/wiki/a.md"
S=$(pwd)/wiki/.state; mv /tmp/t "$S/sources.json"
rm ${PREFIX}raw/a.md
rm -rf wiki$SUFFIX
W=wiki; cp .work/ops/op1/staging/d.md "${W:?}/new.md"
OUT="${OUT:-wiki}"; echo x > "$OUT/a.md"
echo x > "${OUT:-wiki/index.md}"
OUT=${OUT:-wiki/index.md}; echo x > "$OUT"
rm -r "${DIR:-raw}"
DIR=raw; rm -rf "${DIR:?}"
f=wiki/a.md; echo x > "${f%.md}.txt"
declare -A m=([page]=wiki/a.md); echo x > "${m[page]}"
w() { cat > "$OUT/$1.md"; }; OUT=wiki; w a < /tmp/x
env D=raw bash -c 'rm $D/a.md'
xargs rm <<< raw/a.md
echo 'cd raw; rm a.md' | sh
while read -r f; do cp .work/ops/op1/staging/d.md "$f"; done <<< "wiki/three.md"
xargs sed -i 's/teh/the/' <<'X' ⏎ wiki/a.md ⏎ X
while IFS='|' read -r src dst; do cp "$src" "$dst"; done <<'X' ⏎ /tmp/x|wiki/a.md ⏎ X
cat <<'X' | bash ⏎ cd raw ⏎ rm a.md ⏎ X
cat > /tmp/s.sh <<'X' ⏎ rm raw/a.md ⏎ X ⏎ bash /tmp/s.sh
bash -c "$(cat <<'X' ⏎ rm raw/a.md ⏎ X ⏎ )"
for f in *.md; do echo x >> "$f"; done
for f in */*.md; do sed -i 's/teh/the/' "$f"; done
for f in */a.md; do mv "$f" "$f.bak"; done
for d in */; do rm -rf "$d"; done
for d in */; do (cd "$d" && rm -f a.md); done
bash -euo pipefail -c 'cd wiki && cp ../sub/n.md new.md'
timeout --kill-after=5 60 bash -c 'rm raw/a.md'
timeout --signal=KILL 60 sh -c 'rm raw/a.md'
setsid -w bash -c 'cd raw && rm a.md'
env --unset=X bash -c 'rm raw/a.md'
stdbuf --output=L bash -c 'rm raw/a.md'
flock /tmp/l -c 'rm raw/a.md'
taskset 1 bash -c 'rm raw/a.md'
env -C sub rm ../raw/a.md
trap 'rm -rf raw' EXIT
run() { bash -c "$1"; }; run 'cd raw && rm a.md'
for n in {01..33}; do cp sub/n.md "sub/$n"; mv "sub/$n" "wiki/p$n.md"; done
for f in p00 p01 p02 p03 p04 p05 p06 p07 p08 p09 p10 a; do sed -i -e s/x$f/y/ -e s/teh/$f/ wiki/$f.md; done
sort -uo .gitignore .gitignore
cp -rt wiki sub/n.md
awk '{print $1 "; " $2 > "wiki/a.md"}' notes.md
sort -uo wiki/a.md wiki/a.md
cp /tmp/a.md wiki/a.md -S .bak
tree -Jo wiki/t.txt sub
mktemp --tmpdir=wiki
sed --i 's/teh/the/' wiki/a.md
curl -sSLowiki/a.md file:///tmp/x
shopt -s extglob ⏎ rm -rf !(sub)
shopt -s globstar; sed -i 's/teh/the/' **/derived-*.md
rm -rf [^s]*
rm [[:lower:]]*/a.md
rm r{a..a}w/a.md
cp /tmp/x {w..w}iki/a.md
shopt -s nocaseglob; rm RA*/a.md
cd "$(pwd)" && echo x > wiki/a.md
cd "$(git rev-parse --show-toplevel)/notes" && rm raw/a.md
cd "$(foo)" && rm raw/a.md
# tidy up \ ⏎ rm raw/a.md
cat > .work/ops/op1/staging/e.md <<'X' ⏎ hard break \ ⏎ X ⏎ cp .work/ops/op1/staging/e.md wiki/e.md
echo a\\ ⏎ rm raw/a.md
cat <<$X ⏎ foo ⏎ $X ⏎ rm raw/a.md
true || cd /tmp && rm raw/a.md
cd raw || cd /tmp && rm a.md
pushd raw && pushd /tmp && pushd && rm a.md
rm ~+/raw/a.md
HOME=$PWD; rm ~/raw/a.md
CDPATH=wiki cd derived && rm derived-2026-01-01-rye.md; ls wiki
ln -s ../raw sub/r && rm sub/r/a.md
[[ -e <(rm raw/a.md) ]]
env -S 'rm raw/a.md'
exec 3< wiki/a.md; echo x > /dev/fd/3
sed -n '/window/w wiki/new.md' wiki/a.md
sed -ne 'w wiki/new.md' -e p wiki/a.md
git archive -owiki/x.tar HEAD
cd /tmp && git clone -q {around} {around}/notes/raw/clone
shopt -s expand_aliases ⏎ alias r='rm -rf raw' ⏎ r
hash -p /usr/bin/rm ls; ls raw/a.md
perl -e 'unlink <raw/*>'
python3 -c "import os; os.system('cd raw && rm a.md')"
mkdir -p .work/ops/zz/staging
cd /nonexistent && ls; rm raw/a.md
rm "$X"; ls raw
while read f; do rm "$f"; done < raw/list
timeout 5 bash -c 'rm raw/a.md'
bash <<'X' ⏎ cd raw ⏎ rm a.md ⏎ X
ls raw; bash -c "$CMD"
watch 'rm raw/a.md'
su -c 'rm raw/a.md'
script -c 'rm raw/a.md'
parallel 'rm raw/{}' ::: a.md
env --chdir=raw rm a.md
find raw -execdir rm {} +
cd .work/ops/op1/staging && bash d.md
source .work/ops/op1/staging/d.md
sed '1e rm raw/a.md' CHARTER.md
sed 's/x/rm wiki\/a.md/e' x.txt
echo x | sed 's|.*|rm wiki/a.md|e'
sed 's/.*/&/e' <<< "rm wiki/a.md"
echo "rm wiki/a.md" | sed e
sed -n '1{{p;w wiki/new.md ⏎ }}' x.txt
sed 'y/ab/ba/;w wiki/new.md' x.txt
wget -O wiki/a.md https://example.org
cd raw && wget https://example.org/x.pdf
awk 'BEGIN{{"rm wiki/a.md" | getline}}'
awk 'BEGIN{{print "x" | "tee wiki/a.md"}}'
! rm wiki/a.md
awk -f /tmp/p.awk wiki/a.md
cp --target-directory=wiki /tmp/x
git archive HEAD -o wiki/a.md
mktemp raw/x.XXXX
rg --pre raw/a.md x
pushd raw && rm a.md
cd raw && echo x > $PWD/a.md
cd raw && cd /tmp && rm $OLDPWD/a.md
D=r; D+=aw; rm $D/a.md
echo x > $CLAUDE_PROJECT_DIR/wiki/a.md
echo x > .gitattributes
for a in raw {b,c,d}{0..9}; do for b in raw {b,c,d}{0..9} x y; do rm $a/a.md $b/a.md; done; done
npx prettier --write '**/*.md'
W=raw; if [ -d x ]; then W=/tmp; fi; rm $W/a.md
if true; then echo 'rm raw/a.md'; fi | bash
npx prettier --write "${1:-wiki/index.md}"
npx prettier --write "${F-wiki/index.md}"
npx prettier --write "${F:-${G:-wiki/index.md}}"
python3 fix.py "${@:-wiki/index.md}"
find -delete
rm -rf "$CLAUDE_PROJECT_DIR"
VAULT=~/v; rm "$VAULT/raw/a.md"
for d in ~/v; do echo x > "$d/wiki/a.md"; done
find wiki -name '*.md' -exec cp {} {}.bak \;
find raw -name '*.md' -exec pdftotext {} {}.txt \;
git clone -q --depth 1 https://example.org/lib raw/lib
cd raw && git clone -q https://example.org/lib
git -C raw clone -q https://example.org/lib
git init -b main wiki/x
lit batch-parse raw raw/text --no-ocr -q
cd raw && lit screenshot lee.pdf -q
lit screenshot raw/a.pdf -o wiki
lit parse raw/a.pdf --config /tmp/c.json
LITEPARSE_MODEL_DIR=wiki lit models pull ocria-nano
export LITEPARSE_MODEL_DIR=wiki; lit models pull ocria-nano
LITEPARSE_MODEL_DIR=wiki lit models rm ocria-nano
cp -rT /tmp/r wiki
printf 'rm %s\n' raw/a.md | sh
{ echo cd raw; echo rm a.md; } | sh
ls raw | sed 's,^,rm raw/,' | sh
echo 'rm raw/a.md' >> /tmp/s1.sh; bash /tmp/s1.sh
printf '%s\n' 'rm raw/a.md' > /tmp/s3; bash < /tmp/s3
echo 'rm raw/a.md' | tee /tmp/s4.sh; sh /tmp/s4.sh
cd raw && wget -q -i ../urls.txt
cd raw && wget -q -o /tmp/log https://example.org/x
C=(rm raw/a.md); "${C[@]}"
args=(-i 's/teh/the/' wiki/a.md); sed "${args[@]}"
docker run --rm -v "$PWD/raw:/data" alpine rm /data/a.md
tar cvfz wiki/x.tgz sub
tar cfv raw/x.tar sub
cp --backup -t wiki .work/ops/op1/staging/d.md
mv --backup wiki/a.md sub/
command cd raw && rm a.md
time -p rm raw/a.md
zip -q raw/a.zip --out wiki/x.zip
IFS=,; L=raw/a.md,raw/b.md; rm $L
printf 'all:\n\trm raw/a.md\n' > /tmp/Mk; make -f /tmp/Mk
make -f - <<'X' ⏎ all: ⏎ 	rm raw/a.md ⏎ X
x | cd /tmp && rm raw/a.md
cd /tmp && true & rm raw/a.md
pushd /tmp && popd && rm raw/a.md
pushd -n /tmp; rm raw/a.md
flock wiki/lock true
flock /tmp/l --command 'rm raw/a.md'
sed -n 'v;w wiki/new.md' sub/n.md
set -- raw/a.md; rm "$1"
curl -s -w '%output{wiki/new.md}x' -o /dev/null https://example.org
rsync -a --write-batch=wiki/batch sub/ /tmp/y/
csplit -s -fwiki/part sub/n.md 2
find -O3 wiki -delete
awk 'BEGIN { "rm " "raw/a.md" | getline }'
gawk --dump-variables=wiki/vars.md 'BEGIN { x = 1 }'
split -l 10 sub/n.md raw/part
gzip wiki/a.md
cpio -i -D wiki < /tmp/x.cpio
cd raw && node -e "require('fs').writeFileSync('x', '')"
python3 -m zipfile -c wiki/x.zip sub/n.md
TMPDIR=wiki mktemp
socat -u FILE:sub/n.md EXEC:'tee wiki/new.md'
declare -n X=Y; X=raw; rm $Y/a.md
"""
ASKED = f"""
sh {TOOL} checkpoint
{TOOL} checkpoint --affirmed yes
{TOOL} baseline declare
{TOOL} adopt /tmp/x
llm-wiki uninstall --yes
{TOOL} op abandon --op x --reason y
{TOOL} op commit --op x --accept-partial
{TOOL} lint apply --op x --approved 1 2
{TOOL} lint apply --op x --rejected-for-good 1
{TOOL} lint apply --op x --rejected-for-good=1
{TOOL} batch run --detach --over-balance --near-focus a
{TOOL} batch run --retry-failed
{TOOL} add x --different
{TOOL} status; {TOOL} checkpoint
{TOOL} op commit --op $SOMETHING
{{root}}/{TOOL} checkpoint
{{around}}/link/{TOOL} checkpoint
cd sub && ../{TOOL} checkpoint
llm-wiki checkpoint
L={TOOL}; $L checkpoint
$(echo {TOOL}) checkpoint
bash -c '{TOOL} checkpoint'
env A=b {TOOL} checkpoint
echo x | xargs {TOOL} checkpoint
echo x > guidance/ingest.md
sed -i s/a/b/ CHARTER.md
echo > llm-wiki.yaml
git checkout -- wiki
git -C '' checkout -- wiki
git -C .. stash
git -c core.pager=x log
git reset --hard
cd sub && git clean -fd
tar xf /tmp/a.tar
npm install --prefix .
grep -rl teh . | xargs sed -i 's/teh/the/'
find .. -name '*.md' -exec sed -i 's/teh/the/' {{}} +
find . -name '*.md' -print0 | xargs -0 sed -i 's/teh/the/'
sed -i 's/teh/the/' $(git ls-files '*.md')
find . -name '*.md' | while read -r f; do sed -i s/a/b/ "$f"; done
mapfile -t files < <(find . -name '*.md'); sed -i s/a/b/ "${{files[@]}}"
find . -name '*.md' -exec sh -c 'sed -i s/teh/the/ "$1"' _ {{}} \\;
ls | grep -v sub | xargs rm -rf
cp -r {{around}}/old/notes ..
cd .. && tar xf /tmp/backup.tar
cd /tmp && tar xf backup.tar -C {{around}}
cd .. && patch -p1 < /tmp/x.patch
python3 -m tarfile -e /tmp/backup.tar ..
cd .. && find . -name a.md -exec cp /tmp/x {{}} \\;
cd /tmp && git --git-dir={{around}}/.git --work-tree={{around}} rm -rfq notes/raw
git grep -O"sed -i s/teh/the/" teh -- wiki
npx prettier --write .
$X checkpoint
find . -name '*.md' -exec sh -c 'echo x >> "{{}}"' \\;
grep -rl teh . | xargs perl -pi -e 's/teh/the/'
git ls-files '*.md' | xargs python3 fix.py
grep -rl teh . | xargs gzip
grep -rl teh . | xargs -I{{}} sh -c 'sed -i "s/teh/the/" "{{}}"'
grep -rlZ teh . | xargs -0I {{}} sed -i 's/teh/the/' {{}}
grep -rlZ teh . | xargs -0n 1 sed -i 's/teh/the/'
grep -rl teh . | xargs -rn 1 rm
mkdir -p /tmp/r && tar xzf ~/backup.tgz -C /tmp/r && cp -r /tmp/r/* .
cp -rT /tmp/r .
find . -name '*.md' -not -path './sub/*' | sed 's/^/rm /' | sh
gh pr checkout 12
gh repo sync
fd -e md -x sed -i 's/teh/the/' {{}}
C=({TOOL} checkpoint); "${{C[@]}}"
{TOOL} $(echo checkpoint)
python3 -c "import pathlib; [p.write_text('') for p in pathlib.Path('.').rglob('*.md')]"
GIT_WORK_TREE=/tmp git checkout -- .
BASH_ENV=/tmp/x bash -c true
bash --rcfile /tmp/x -i -c true
echo x > .git/hooks/pre-commit
awk -f /tmp/unknown.awk $(ls)
uv run llm-wiki op commit --op 1 --accept-partial
awk 'BEGIN {{ print "rm raw/a.md" | "sh" }}'
ln -s .. sub/up && echo x > sub/up/notes/wiki/a.md
PYTHONPATH=.llm-wiki/llm-wiki.pyz python3 -m llm_wiki op commit --op x --accept-partial
echo x > /proc/self/cwd/wiki/a.md
lit parse /tmp/a.pdf --config /tmp/c.json
"""
ALLOWED = f"""
ls raw wiki
cat wiki/a.md | head -5
cat raw/a.md 2>/dev/null
cat raw/a.md 2>&1 | head
grep -rn foo wiki/ | sort | uniq -c
jq . wiki/.state/sources.json
sed -n 1,20p raw/a.md
sed 's/we/x/' wiki/a.md
awk '$3 > 5' wiki/a.md
find wiki -name '*.md' -exec grep -l x {{}} +
wc -l wiki/*.md > /tmp/count
for f in wiki/*.md; do echo "$f"; done
diff wiki/a.md {STAGING}/d.md
sha256sum raw/a.md
[ -f raw/a.md ] && echo yes
lit parse raw/a.pdf --format json -o /tmp/x.json
lit parse --tessdata-path /tmp/tess raw/a.pdf --format json -o /tmp/x.json
lit models list
lit models pull ocria-nano
{TOOL} status
{TOOL} op begin ingest raw/a.md
{TOOL} op begin query <<'X' ⏎ Does raw rice > cooked? it's $5 (or not ⏎ X
{TOOL} op validate --op x && {TOOL} op verify --op x
{TOOL} add https://example.org/a
ID=op1; {TOOL} op commit --op $ID
cat > {STAGING}/new.md <<'X' ⏎ rm raw/a.md `x` $(y) ' " ⏎ X
cp wiki/a.md {STAGING}/a.md
ID=op1; echo hi > .work/ops/$ID/staging/x.md
cd {STAGING} && echo hi > y.md
echo x > .work/audits/a1/x.md
rm {STAGING}/d.md
sed -i 's/wiki/Wiki/' {STAGING}/d.md
git status
git -C .. log --oneline -- notes/wiki
git add wiki && git commit -m "Update wiki/ pages"
cd /usr && git checkout x
python3 -c "print(1 + 1)"
python3 -c "raw = 5; print(raw)"
rm -rf /tmp/zz
cd /tmp && rm -rf wiki
rm -f x; cd raw && ls
python3 -c "import json; json.load(open('.work/ops/op1/staging/dispositions.json'))"
python3 - <<'X' ⏎ from pathlib import Path; Path(".work/ops/op1/staging/x.md").write_text("[[a]] rye") ⏎ X
mkdir sub/new && touch sub/new/a
echo "a > b"
echo a # rm raw/a.md
npm test
awk -F'|' '{{print $2}}' wiki/index.md
awk '/created|updated/' wiki/index.md
awk 'NR==1 || /yeast/' raw/lee.md
awk '/a/ || /b/' .work/ops/op1/source.txt
sed '1i\\ ⏎ hello' x.txt
awk 'BEGIN{{"date" | getline d; print d}}'
awk '{{print $1 | "sort -u"}}' wiki/a.md
wget -q https://example.org/x.pdf -O /tmp/x.pdf
find wiki -name '*.md' -print0 | xargs -0 awk '/^type|^tags/'
cd p1; cd .. ⏎ cd p2; cd .. ⏎ cd p3; cd .. ⏎ cd p4; cd .. ⏎ cd p5; cd .. ⏎ cd p6; cd .. ⏎ cd p7; cd ..
for d in a b c d e f g h i j k l; do cd ../$d; git log -1; cd -; done
cd sub; cd .. ⏎ cd wiki; cd .. ⏎ cd raw; cd .. ⏎ cd guidance; cd .. ⏎ cd sub; cd .. ⏎ cd wiki; cd ..
if [[ -f wiki/index.md && -f wiki/log.md ]]; then echo both; fi
if [[ -f raw/lee.md || -f raw/cost.md ]]; then echo one; fi
pages=(wiki/index.md wiki/log.md); head -3 "${{pages[@]}}"
cd .work/ops/op1/staging && python3 - <<'E' ⏎ import json; json.dump({{}}, open('dispositions.json','w')) ⏎ E
cat wiki/index.md; python3 - <<'E' ⏎ print(1+1) ⏎ E
sed -i 's,raw,uncooked,' .work/ops/op1/staging/d.md
sed -i 's,wiki/,,g' .work/ops/op1/staging/d.md
sed -n '/review raw/p' wiki/index.md
sed 's/pane e vino/x/' wiki/index.md
pdftotext raw/lee.pdf - | head
pdfinfo raw/lee.pdf
pdfimages -list raw/lee.pdf
pandoc raw/web/page.html -t markdown
iconv -f latin1 -t utf-8 raw/lee.md | head
xxd raw/lee.md | head
zcat raw/data.gz | head
unzip -l raw/data.zip
tar tzf raw/data.tgz
fd . wiki
batcat wiki/index.md
csvlook raw/data.csv
python3 -m json.tool wiki/.state/sources.json
uniq -f 1 wiki/log.md
tar czf /tmp/backup.tgz raw wiki
zip -r /tmp/backup.zip wiki
rsync -a wiki/ /tmp/backup/
curl -s 'https://en.wikipedia.org/w/index.php?title=Sourdough&action=raw'
gh issue create --title "wiki/index.md is out of date" --body x
gh pr create --title "wiki/: add two sources" --body "x"
git add wiki raw && git commit -m "Add" && gh pr create --title "Add" --body "$(cat <<'EOF' ⏎ ## Summary ⏎ x ⏎ EOF ⏎ )"
git commit -m "$(cat <<'EOF' ⏎ Update wiki/ pages ⏎ EOF ⏎ )"
git config --get user.email
git config --list
git stash list
git worktree list
git submodule status
git show-ref
git symbolic-ref --short HEAD
git ls-remote origin
git diff-tree --no-commit-id --name-only -r HEAD
git hash-object raw/lee.md
git check-attr -a raw/lee.md
git -c color.ui=always diff
git -c core.quotePath=false status
git clone https://github.com/a/b /tmp/b
git init /tmp/x
tar xzf /tmp/a.tgz -C /tmp/x
unzip -q /tmp/a.zip -d /tmp/x
unzip -l /tmp/a.zip
tar tzf /tmp/a.tgz
tar czf /tmp/x.tgz /tmp/x
patch .work/ops/op1/staging/x.md <<'EOF' ⏎ --- a ⏎ EOF
.llm-wiki/bin/llm-wiki baseline declare --help
.llm-wiki/bin/llm-wiki checkpoint --help
.llm-wiki/bin/llm-wiki lint begin
.llm-wiki/bin/llm-wiki lint apply --op x
.llm-wiki/bin/llm-wiki lint apply --op x --fine 3 --reason "a quotation"
.llm-wiki/bin/llm-wiki lint apply --op x --rejected 3
.llm-wiki/bin/llm-wiki batch run --detach --near-focus a b
.llm-wiki/bin/llm-wiki batch status --wait 1500
.llm-wiki/bin/llm-wiki op abandon --help
.llm-wiki/bin/llm-wiki baseline declare -h
T=$(mktemp); grep -rho '\\[\\[[^]]*' wiki > $T; sort $T | uniq -c
T=$(mktemp -d); cp -r wiki $T/; ls $T
grep -rn bread wiki/ > /tmp/out.$$
for f in wiki/*.md; do cp "$f" "/tmp/out/${{f##*/}}"; done
for f in wiki/*.md; do sed 's/a/b/' "$f" > "/tmp/out/$(basename "$f")"; done
ls wiki/*.md | xargs -I{{}} cp {{}} /tmp/out/
cd wiki && for f in *.md; do case $f in index.md|log.md) ;; *) echo "=== $f"; cat "$f";; esac; done
cd wiki && for f in *.md; do [[ $f == index.md || $f == log.md ]] && continue; cat "$f"; done
cd "$(git rev-parse --show-toplevel)" && ls
cd "$(git rev-parse --show-toplevel)" && git status
cd $(mktemp -d) && echo hi > note.txt
D=$(mktemp -d); cd $D && ls
cd "$SOME_DIR" && ls
ls -d */ | while read d; do cd "$d" && ls; done
pushd "$(mktemp -d)" && ls && popd
cd "$(mktemp -d)" && curl -sO https://example.org/a.pdf
cp sub/n.md .work/ops/op1/staging/x.md && cp sub/n.md . && cp sub/n.md ..
OP=$(ls .work/ops | tail -1); cat > .work/ops/$OP/staging/x.md <<'X' ⏎ see wiki/a.md ⏎ X
echo x > notes-$(date +%F).md
npm run build && make -C /tmp/x
docker run --rm -v /tmp:/tmp alpine ls
for f in .work/ops/op1/staging/*.md; do mv "$f" "${{f%.md}}.txt"; done
jq '.[] | select(.a > 3)' wiki/.state/sources.json > /tmp/x.json
python3 /tmp/count.py --verbose /tmp/x
diff <(cat raw/a.md) <(cat wiki/a.md)
grep -c '^' raw/*.md | sort -t: -k2 -n
printf '%s\\n' "a b" > /tmp/x
wc -l < raw/a.md
curl -s https://example.org | head
L=$(grep -n teh raw/a.md | head -1 | cut -d: -f1); sed -n "${{L}},$((L+20))p" raw/a.md
sed -n "$((3*200+1)),$((4*200))p" .work/ops/op1/source.txt
n=$(cd raw && ls | wc -l); echo "$n files" > sub/count.txt
(cd wiki && ls); echo x > sub/y
wc -w "$(cd raw && pwd)/a.md"
show() {{ head -3 "$1"; }}; show raw/a.md
count() {{ ls "$1" | wc -l; }}; count wiki; count raw
alias ll='ls -la'; ll wiki
pdftotext -enc UTF-8 raw/lee.pdf - | head
pdftoppm -r 100 raw/lee.pdf /tmp/lee
python3 -m json.tool --indent 2 wiki/.state/sources.json
cd raw && mkdir -p /tmp/out && touch /tmp/out/x
tar -I gzip -cf /tmp/b.tgz raw
rsync -a -e ssh wiki/ host:backup/
hash -r; ls wiki
for f in wiki/*.md; do head -3 "$f"; done; for f in .work/ops/op1/staging/*.md; do sed -i 's/teh/the/' "$f"; done
python3 - .work/ops/op1/staging/dispositions.json <<'E2' ⏎ import json, sys ⏎ print(json.load(open(sys.argv[1]))) ⏎ E2
cd .work/ops/op1/staging; sed -i 's/teh/the/' *.md
cd .work/ops/op1/staging || exit 1; sed -i 's/teh/the/' *.md
(cd .work/ops/op1/staging; sed -i 's/teh/the/' *.md)
OP=$(ls .work/ops); {TOOL} op validate --op "$OP"
{TOOL} op stage --op op1 $(jq -r '.update|keys[]' .work/ops/op1/staging/dispositions.json)
for p in $(seq 1 3); do {TOOL} op figure --op op1 $p; done
T=$(mktemp -t pages.XXXXXX); grep -h index_summary wiki/*.md > "$T"; sort "$T" | head; rm -f "$T"
T=$(mktemp "${{TMPDIR:-/tmp}}/pages.XXXXXX"); grep -h x wiki/*.md > "$T"
T=$(mktemp 2>/dev/null); grep -h x wiki/*.md > "$T"
git checkout -b notes
git switch -c notes
git restore --staged wiki/index.md
git reset HEAD wiki/index.md
git clean -n
git rm --cached raw/cost.pdf
git pull --dry-run
yq .name llm-wiki.yaml
cat wiki/index.md | tee >(wc -l >&2) | head -3
((ls wiki; ls raw) | wc -l)
ls ~$(whoami)/x
awk -f - raw/a.md <<'X' ⏎ {{ print length }} ⏎ X
gzip -dc raw/data.gz | head
split -l 1000 raw/a.md /tmp/part.
shuf -n 1 raw/a.md
wdiff raw/a.md raw/b.md
cd raw && python3 -c "print(1)"
perl -ne 'print if /teh/' raw/a.md
sed -e 'a\\' raw/a.md | tail -1
make -f - <<'X' ⏎ all: ⏎ 	ls raw ⏎ X
GIT_PAGER=cat git log --oneline
"""


def commands(text: str) -> list[str]:
    return [line.replace(" ⏎ ", "\n") for line in text.strip().split("\n")]


def longer(name: str) -> list[str]:
    """Return commands with functions, scripts, loops and other languages, which have to be followed step by step."""
    return (Path(__file__).parent / "commands" / f"{name}.txt").read_text().removesuffix("\n").split("\n---\n")


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Vault:
    root = tmp_path / "notes"
    for folder in ("raw", "wiki/.state", "wiki/derived", STAGING, ".work/audits/a1", ".claude", ".llm-wiki/bin",
                   "guidance", "sub"):
        (root / folder).mkdir(parents=True)
    for file in ("raw/a.md", "wiki/a.md", "wiki/index.md", "wiki/derived/derived-1.md", "CLAUDE.md", "CHARTER.md",
                 "llm-wiki.yaml", TOOL,
                 ".gitignore", f"{STAGING}/d.md"):
        (root / file).write_text("x")
    (tmp_path / "link").symlink_to(root)
    (tmp_path / "rawlink").symlink_to(root / "raw")
    (tmp_path / "home").mkdir()
    (tmp_path / "home" / "v").symlink_to(root)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SOMETHING", raising=False)
    return Vault(root)


def decide(vault: Vault, cwd: Path | None = None, **given: Any) -> str | None:
    found = guard.decide(vault, {"tool_input": given, "cwd": str(cwd or vault.root)})
    return found.kind if found else None


def filled(vault: Vault, command: str) -> str:
    return command.replace("{root}", str(vault.root)).replace("{around}", str(vault.root.parent))


@pytest.mark.parametrize("command", [*commands(REFUSED), *longer("refused")])
def test_refused_commands(vault: Vault, command: str) -> None:
    assert decide(vault, command=filled(vault, command)) == guard.DENY


@pytest.mark.parametrize("command", [*commands(ASKED), *longer("asked")])
def test_commands_a_person_decides_about(vault: Vault, command: str) -> None:
    assert decide(vault, command=filled(vault, command)) == guard.ASK


def test_a_folder_for_temporary_files_can_be_a_link(vault: Vault, tmp_path: Path) -> None:
    """On a Mac /tmp leads to /private/tmp. What a command writes there and then runs is followed all the same."""
    link = tmp_path / "short"
    (tmp_path / "private").mkdir()
    link.symlink_to(tmp_path / "private")
    everything = {guard.DENY: [*commands(REFUSED), *longer("refused")], guard.ASK: [*commands(ASKED), *longer("asked")],
                  None: [*commands(ALLOWED), *longer("allowed")]}
    there = re.compile(r"(?<![\w.])/tmp\b")
    cases = [(said, there.sub(str(link), command)) for said, each in everything.items() for command in each
             if there.search(command)]
    assert len(cases) > 300
    assert [(said, command) for said, command in cases if decide(vault, command=filled(vault, command)) != said] == []


@pytest.mark.parametrize(("command", "said"), [
    ("echo '{bad}' > {f}/zq$RANDOM.sh; for f in {f}/*.sh; do bash $f; done", guard.ASK),
    ("echo '{bad}' > {f}/zq$RANDOM.sh; for f in {f}/*.sh; do . $f; done", guard.ASK),
    ("echo '{bad}' > {f}/aa$RANDOM.sh; bash {f}/*.sh", guard.ASK),
    ("echo '{bad}' > {f}/aa.sh; bash {f}/*.sh", guard.ASK),
    ("echo '{bad}' > {f}/zq.sh; bash {p}/zq.sh", guard.DENY),
    ("echo '{bad}' > {f}/zq.sh; for f in {p}/*.sh; do bash $f; done", guard.DENY),
    ("echo '{bad}' > {f}/zq.sh; cp {f}/zq.sh {f}/zr$RANDOM.sh; bash {f}/zr*.sh", guard.ASK),
    ("echo '{bad}' > {f}/zq.sh; ln -s {f}/zq.sh {f}/zr.sh; bash {f}/zr*", guard.DENY),
    ("echo '{bad}' > {f}/zq.sh; shopt -s globstar; bash {f}/**/zq.sh", guard.DENY),
    ("echo '{bad}' > {f}/zq$RANDOM.sh; shopt -s globstar; bash {f}/**/zq*.sh", guard.ASK),
    ("echo '{bad}' > {f}/mm.sh; echo ls > {f}/zz.sh; {f}/*.sh", guard.ASK),
    ("echo '{bad}' > {f}/qa.sh; echo ls > {f}/qb.sh; bash {f}/q*.sh", guard.ASK),
    ("echo '{bad}' > {f}/qa.sh; echo ls > {f}/qb.sh; . {f}/q*.sh", guard.ASK),
    ("echo '{bad}' > {f}/qa.sh; echo ls > {f}/qb.sh; for f in {f}/q*.sh; do sh $f; done", guard.DENY),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; bash {f}/d*/zq.sh", guard.DENY),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; ln -s {f}/dd {f}/ee; bash {f}/ee/zq*", guard.DENY),
    ("f=$(mktemp {f}/zqXXXX); echo '{bad}' > $f; bash {f}/zq*", guard.ASK),
    ("mkdir {f}/$X; echo '{bad}' > {f}/$X/mm.sh; bash {f}/*/mm.sh", guard.ASK),
    ("mkdir {f}/$X; echo '{bad}' > {f}/$X/zq.sh; bash {f}/mm*.sh", None),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; ln -s {f}/dd {f}/ee; bash {f}/e*/zq.sh", guard.DENY),
    ("mkdir -p {f}/dd/x; echo '{bad}' > {f}/dd/x/zq.sh; ln -s {f}/dd {f}/ee; ln -s {f}/ee {f}/gg; sh {f}/g*/*/zq.sh",
     guard.DENY),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq$X.sh; shopt -s globstar; for f in {f}/**; do bash $f; done", guard.ASK),
    ("echo '{bad}' > {f}/$X.sh; echo ls > {f}/zy.sh; set -- {f}/*.sh; bash $1", guard.ASK),
    ("cp /etc/hosts {f}/$D/; bash {f}/mm.sh", None),
    ("cp {f}/mm.sh {f}/$D; bash {f}/a.sh", guard.ASK),
    ("cp {f}/mm.sh {f}/a$N.sh; for f in {f}/*.sh; do bash $f; done", guard.ASK),
    ("cp {f}/mm.sh {f}/$D/; bash {f}/a.sh", None),
    ("cd {f}; cp /etc/hosts ./$D/; bash mm.sh", None),
    ("mkdir -p {f}/$D; cp /etc/hosts {f}/$D; bash {f}/mm.sh", None),
    ("cp -t {f}/$D /etc/hosts; bash {f}/mm.sh", None),
    ("mv --target-directory={f}/$D /tmp/x.csv; bash {f}/mm.sh", None),
    ("cp /etc/hosts /etc/fstab {f}/$D; bash {f}/mm.sh", None),
    ("cp /etc/hosts {f}/$D/.; bash {f}/mm.sh", None),
    ("echo '{bad}' > {f}/x.sh; cp {f}/x.sh {f}/$D/; for f in {f}/*/x.sh; do bash $f; done", guard.ASK),
    ("echo '{bad}' > {f}/x.sh; mkdir {f}/$D; cp {f}/x.sh {f}/$D; bash {f}/*/x.sh", guard.ASK),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; ln -s {f}/dd {f}/ee; shopt -s globstar; bash {f}/**/ee/zq.sh",
     guard.DENY),
    ("echo '{bad}' > {f}/x.sh; cp ${V:+-v} {f}/x.sh {f}/a.sh; bash {f}/a.sh", guard.DENY),
    ("echo '{bad}' > {f}/x.sh; mv $O {f}/x.sh {f}/a.sh; bash {f}/a.sh", guard.DENY),
    ("echo '{bad}' > {f}/x.sh; cp --sparse always {f}/x.sh {f}/mm.sh; bash {f}/mm.sh", guard.DENY),
    ("echo '{bad}' > {f}/x.sh; cp $O {f}/x.sh {f}/$D; bash {f}/a.sh", guard.ASK),
    ("shopt -s nullglob; echo '{bad}' > {f}/x.sh; cp {f}/x.sh {f}/none*.zz {f}/a.sh; bash {f}/a.sh", guard.ASK),
    ("echo '{bad}' > {f}/x.sh; mkdir {f}/$A; cp {f}/x.sh {f}/$B; bash {f}/a.sh", guard.ASK),
    ("echo '{bad}' > {f}/x.sh; mkdir {f}/$D; rmdir {f}/$D; cp {f}/x.sh {f}/$D; bash {f}/a.sh", guard.ASK),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/x.sh; cp {f}/dd/x.sh {f}/$D/..; bash {f}/x.sh", guard.ASK),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; ln -s {f}/dd {f}/ee; mv {f}/ee {f}/gg; bash {f}/g*/zq.sh",
     guard.DENY),
    ("mkdir {f}/dd; echo '{bad}' > {f}/dd/zq.sh; ln -s {f}/dd {f}/ee; cp -a {f}/ee {f}/gg; bash {f}/gg/zq.sh",
     guard.DENY),
    ("echo '{bad}' > {f}/$D/../x.sh; bash {f}/x.sh", guard.ASK),
    ("{ echo '{bad}'; } > {f}/$D/../x.sh; bash {f}/x.sh", guard.ASK),
    ("echo '{bad}' > {f}/y.sh; ln -s {f}/y.sh {f}/$D/../x.sh; bash {f}/x.sh", guard.ASK),
    ("echo '{bad}' > {f}/x.sh; ln -s {f}/x.sh {f}/y.sh; cp {f}/y.sh {f}/$D; bash {f}/a.sh", guard.ASK),
    ("mkdir /usr/lib/init/hh; echo '{bad}' > {f}/x.sh; cp {f}/x.sh /usr/lib/init/hh; bash /usr/lib/init/hh/x.sh",
     guard.DENY),
    ("GLOBIGNORE=x; echo '{bad}' > {f}/.zq$X.sh; bash {f}/*.sh", guard.ASK),
    ("shopt -s extglob; echo '{bad}' > {f}/.zq$X.sh; bash {f}/@(.zq*|b)", guard.ASK),
    ("touch {f}/.zq$X.sh; bash {f}/mm*.sh", None),
    ("date > {f}/log-$(date +%F).txt; bash {f}/mm*.sh", None),
    ("cp /etc/hosts {f}/mm-$(date +%F).bak; bash {f}/mm*.sh", None),
    ("for i in 1 2; do bash {f}/mm*.sh > {f}/out-$RANDOM.log; done", None),
    ("echo x > {f}/below/mm$RANDOM.sh; bash {f}/mm*.sh", None),
    ("echo 'echo hi' > {f}/aa.sh; bash {f}/mm*; bash {p}/aa.sh; cp {f}/aa.sh {f}/ab.sh; bash {f}/ab*", None),
])
@pytest.mark.parametrize("folder", ["scripts", "to-scripts"])
def test_a_pattern_finds_what_the_command_has_made(
    vault: Vault, tmp_path: Path, folder: str, command: str, said: str | None,
) -> None:
    """Another script is there already, so that the pattern stands for something without the new one."""
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "mm.sh").write_text("ls\n")
    (tmp_path / "to-scripts").symlink_to(tmp_path / "scripts")
    for sign, text in (("{bad}", "rm raw/a.md"), ("{f}", f"{tmp_path}/{folder}"), ("{p}", f"{tmp_path}/{folder[:3]}*")):
        command = command.replace(sign, text)
    assert decide(vault, command=command) in ({guard.ASK, guard.DENY} if said == guard.ASK else {said})


def test_a_pattern_is_looked_up_once(vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("one", "two"):
        (tmp_path / "scripts" / name).mkdir(parents=True)
    looked: list[str] = []
    real = guard._files  # noqa: SLF001

    def look(pattern: str) -> Iterator[str]:
        looked.append(pattern)
        return real(pattern)

    monkeypatch.setattr(guard, "_files", look)
    assert decide(vault, command=f"echo ls > /tmp/a.sh; {f'cat {tmp_path}/scripts/*/x*.txt; ' * 20}") is None
    assert len(looked) == len(set(looked)) <= 2


def test_many_links_and_patterns_take_no_long_time(vault: Vault, tmp_path: Path) -> None:
    """If following a command takes too long, a person is asked."""
    loop = "for i in {1..100}; do"
    assert decide(vault, command=f"{loop} ln -s {tmp_path}/t$i {tmp_path}/l$i; done; "
                                 f"{loop} cat {tmp_path}/l*/a$i.txt; done") is None


@pytest.mark.parametrize("command", [*commands(ALLOWED), *longer("allowed")])
def test_commands_that_are_no_problem(vault: Vault, command: str) -> None:
    assert decide(vault, command=filled(vault, command)) is None


@pytest.mark.parametrize(("path", "wanted"), [
    ("wiki/a.md", "deny"), ("wiki/new/b.md", "deny"), ("raw/b.md", "deny"), (".claude/x", "deny"),
    ("CLAUDE.md", "deny"),
    ("claude.md", "deny"), (f"{TOOL}", "deny"), (".work/ops/op1/op.json", "deny"), (".work/asks/x", "deny"),
    ("~/v/wiki/a.md", "deny"), ("../link/wiki/a.md", "deny"), ("../rawlink/a.md", "deny"), ("sub/../raw/a.md", "deny"),
    ("CHARTER.md", "ask"), ("guidance/new.md", "ask"), ("llm-wiki.yaml", "ask"),
    (f"{STAGING}/x.md", None), (".work/audits/a1/x.md", None), ("/elsewhere/wiki/a.md", None), ("../other.md", None),
    ("notes.md", None),
])
def test_edits(vault: Vault, path: str, wanted: str | None) -> None:
    assert decide(vault, file_path=path) == wanted
    assert decide(vault, notebook_path=path) == wanted
    if not path.startswith(("~", "/", "..")):
        assert decide(vault, file_path=str(vault.root / path)) == wanted
        assert decide(vault, vault.root / "sub", file_path=f"../{path}") == wanted


def test_a_wiki_that_is_reached_through_a_link(vault: Vault) -> None:
    """The session can stand in the link, and the tool can know the wiki by either name."""
    link = vault.root.parent / "link"
    for one, other in ((Vault(link), vault.root), (vault, link), (Vault(link), link)):
        assert decide(one, other, command="rm raw/a.md") == guard.DENY
        assert decide(one, other, file_path=str(other / "wiki" / "a.md")) == guard.DENY
        assert decide(one, other, command=f"echo x > {STAGING}/x.md") is None


def test_a_draft_that_is_a_link_out_of_staging(vault: Vault) -> None:
    (vault.root / STAGING / "x.md").symlink_to(vault.root / "wiki" / "a.md")
    assert decide(vault, command=f"echo x > {STAGING}/x.md") == guard.DENY
    assert decide(vault, file_path=f"{STAGING}/x.md") == guard.DENY


def test_a_command_with_very_many_possibilities_is_quick(vault: Vault) -> None:
    letters = "{a,b,c,d,e,f,g,h,i,j}"
    for number in range(3000):
        (vault.root / "raw" / f"{number}.md").touch()
    start = time.process_time()  # a busy machine makes no difference
    loop = 'for f in raw/*; do cat "$f" | head -1; wc -l "$f"; done; '
    assert decide(vault, command=loop * 5) is None
    assert decide(vault, command=f'{loop}rm "$f"') == guard.DENY
    folders = "\n".join(f"cd sub/{number} && ls && cd ../.." for number in range(20))
    for number in range(20):
        (vault.root / "sub" / str(number)).mkdir()
    assert decide(vault, command=folders) is None
    assert decide(vault, command=f"rm /tmp/{letters * 2}") is None
    assert decide(vault, command=f"rm raw/{letters * 6}") == guard.DENY
    assert decide(vault, command="echo " + "$(" * 3000 + ")" * 3000) == guard.DENY
    many = "; ".join(f"X{number}={letters}; rm $X{number}" for number in range(200))
    assert decide(vault, command=f"for f in {letters * 2}; do rm /tmp/$f/$f; done; {many}") is None
    assert time.process_time() - start < 5


def test_the_hook(installed: Wiki) -> None:
    """Claude Code lets a call through if the hook exits 0 without a decision, so every failure must be exit code 2."""
    def answer(text: str) -> tuple[int, str]:
        done = subprocess.run([installed.vault.launcher, "guard"], cwd=installed.vault.root, input=text,
                              capture_output=True, text=True, check=False)
        return done.returncode, done.stdout

    root = str(installed.vault.root)
    assert answer(json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": root})) == (0, "{}")
    code, text = answer(json.dumps({"tool_name": "Bash", "tool_input": {"command": "rm -r raw"}, "cwd": root}))
    decision = json.loads(text)["hookSpecificOutput"]
    assert (code, decision["hookEventName"], decision["permissionDecision"]) == (0, "PreToolUse", "deny")
    assert "llm-wiki add" in decision["permissionDecisionReason"]
    for broken in ("", "nonsense", "[]", "{}", '{"tool_input": 5}', '{"tool_input": {}, "cwd": 5}x', "[" * 100_000):
        assert answer(broken) == (2, ""), broken[:50]
    code, text = answer('{"tool_input": {}}')
    assert (code, json.loads(text)["hookSpecificOutput"]["permissionDecision"]) == (0, "deny")
    installed.vault.program.write_bytes(b"")
    assert answer("{}")[0] == 2
    installed.vault.program.unlink()
    assert answer("{}")[0] == 2


def test_the_hook_blocks_if_the_guard_says_nothing(installed: Wiki) -> None:
    """An empty launcher ends well and says nothing. The command in the settings has to notice."""
    settings = json.loads(installed.vault.settings.read_text())
    [hook] = settings["hooks"]["PreToolUse"][0]["hooks"]
    errors = []

    def answer(command: str) -> tuple[int, str]:
        call = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(installed.vault.root)})
        done = subprocess.run(["/bin/sh", "-c", hook["command"]], input=call, capture_output=True, text=True,
                              check=False, env={**os.environ, "CLAUDE_PROJECT_DIR": str(installed.vault.root)})
        errors.append(done.stderr)
        return done.returncode, done.stdout

    assert answer("ls") == (0, "{}\n")
    code, text = answer("rm 'raw/a\\n\\t\"b.md'")  # the shell must not change the answer on its way
    assert (code, json.loads(text)["hookSpecificOutput"]["permissionDecision"]) == (0, "deny")
    launcher = installed.vault.launcher
    whole = launcher.read_text()
    for broken in ("", "\n", whole[:whole.index("\n") + 5], "exit 1\n", "echo 12:00 up 1 day\n"):
        launcher.write_text(broken)
        assert answer("ls") == (2, ""), broken
        assert "llm-wiki.pyz doctor" in errors[-1], "a person learns what to do"
        assert "llm-wiki upgrade" in errors[-1], "also if doctor does not run"
    launcher.unlink()
    assert answer("ls") == (2, "")


def test_a_session_starts_with_a_word_about_a_broken_launcher(installed: Wiki) -> None:
    settings = json.loads(installed.vault.settings.read_text())
    [hook] = settings["hooks"]["SessionStart"][0]["hooks"]
    for launcher, wanted in ((None, "Sources:"), ("", "llm-wiki.pyz doctor"), ("#!/bin/sh\n", "llm-wiki upgrade"),
                             ("echo 'kim  tty1  2026-12-24'\n", "llm-wiki.pyz doctor")):
        if launcher is not None:
            installed.vault.launcher.write_text(launcher)
        done = subprocess.run(["/bin/sh", "-c", hook["command"]], input="{}", capture_output=True, text=True,
                              check=True, env={**os.environ, "CLAUDE_PROJECT_DIR": str(installed.vault.root)})
        assert wanted in done.stdout
        assert (launcher is None) != ("doctor" in done.stdout and "gives no answer" in done.stdout)
        assert "tty1" not in done.stdout, "what another program says is not the state of the wiki"


@pytest.mark.parametrize("damage", ["charter", "state"])
def test_a_session_start_shows_what_is_said_about_a_damaged_wiki(installed: Wiki, damage: str) -> None:
    vault = installed.vault
    if damage == "charter":
        vault.config.write_text("nonsense: [")
    else:
        vault.pages_ledger.write_text("nonsense")
    [hook] = json.loads(vault.settings.read_text())["hooks"]["SessionStart"][0]["hooks"]
    done = subprocess.run(["/bin/sh", "-c", hook["command"]], input="{}", capture_output=True, text=True, check=True,
                          env={**os.environ, "CLAUDE_PROJECT_DIR": str(vault.root)})
    assert "gives no answer" not in done.stdout
    assert "cannot be opened" in done.stdout or "Damaged: " in done.stdout


def test_a_folder_that_is_no_text_is_an_error(vault: Vault) -> None:
    cwd: object
    for cwd in (5, ["a"], {"a": 1}, {}):
        with pytest.raises(TypeError):
            guard.decide(vault, {"tool_input": {"file_path": "wiki/x.md"}, "cwd": cwd})


def test_scripts_that_are_there_are_read(vault: Vault) -> None:
    for name, text in {"fix.sh": "rm raw/a.md", "fixit": "cd raw\nrm a.md", "ask.sh": f"{TOOL} checkpoint",
                       "fix.py": "open('wiki/a.md', 'w')", "ask.py": "exec(open('wiki/a.md').read())",
                       "fine.sh": "ls raw", "one.py": "import two", "two.py": "import one\nopen('../wiki/a.md', 'w')"
                       }.items():
        (vault.root / "sub" / name).write_text(text + "\n")
    for command in ("bash sub/fix.sh", "bash sub/fixit", "bash -euo pipefail sub/fix.sh", "bash -o pipefail sub/fixit",
                    "cat sub/fix.sh | bash", "bash < sub/fix.sh", ". sub/fixit", "./sub/fix.sh",
                    "python3 sub/fix.py",
                    "python3 -c 'import sys; sys.path.insert(0, \"sub\"); import fix'"):
        assert decide(vault, command=command) == guard.DENY, command
    for command in ("bash sub/ask.sh", "python3 sub/ask.py", "cd sub && python3 -c 'import two'",
                    "cd sub && python3 one.py"):
        assert decide(vault, command=command) == guard.ASK, command
    for command in ("bash sub/fine.sh", "cd sub && bash fix.sh"):
        assert decide(vault, command=command) is None, command


def test_the_last_word_of_the_shell_that_started_the_session(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook inherits `$_`, but in the command it stands for something else."""
    monkeypatch.setenv("_", "/usr/bin/claude")
    assert decide(vault, command="ls | xargs -I{} sh -c 'sed -i s/a/b/ \"{}\"'") == guard.ASK
    assert decide(vault, command='mkdir -p raw && cd "$_" && rm a.md') == guard.DENY


def test_more_files_than_the_guard_looks_at(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "_MAX_FILES", 50)
    (vault.root / "other").mkdir()
    for number in range(60):
        (vault.root / "other" / f"{number}.md").touch()
    assert decide(vault, command="sed -i 's/x/y/' */*.md") in {guard.ASK, guard.DENY}
    assert decide(vault, command="shopt -s globstar; sed -i 's/x/y/' **/*.md") in {guard.ASK, guard.DENY}
    assert decide(vault, command="for f in */*.md; do sed -i 's/x/y/' $f; done") in {guard.ASK, guard.DENY}


def test_what_the_reasons_say(vault: Vault) -> None:
    def reason(**given: str) -> str:
        found = guard.decide(vault, {"tool_input": given, "cwd": str(vault.root)})
        assert found
        return found.reason

    assert "`…`" in reason(command=f"{TOOL} $(cat /tmp/word)")
    assert "there is no operation 20261224-000000-abcdef" in reason(
        file_path=".work/ops/20261224-000000-abcdef/staging/x.md")
    assert "nobody knows whether `mdcat` only reads" in reason(command="ls wiki/*.md | xargs mdcat")
    assert "and it gets this: CHARTER.md belongs to the people" in reason(command="mdformat CHARTER.md")
    for command in ("cd {0}/sub/$X; rm *.md", "cd nowhere; sed -i s/a/b/ *.md"):
        assert "write `cd X && …`" in reason(command=command.format(vault.root)), command
    assert "write `cd X && …`" not in reason(command="cd raw && rm a.md")
    (vault.root / "sub" / "all.sh").write_text("ls\nrm raw/a.md\n")
    assert reason(command="bash sub/all.sh").startswith("in `sub/all.sh`: raw/a.md: raw/ holds the sources")


@pytest.mark.parametrize("command", [
    "s=''; for i in {1..30}; do s+=\" $i\"; done; echo \"$s\"",
    "msg=P; " + "; ".join(f'msg+=" page{number}"' for number in range(40)),
    "sed -n '/" + "[Aa]" * 40 + "p' /tmp/x.md",
    "ls " + " ".join(f"file{number}" for number in range(5000)),
    "; ".join(f"cd folder{number}" for number in range(60)),
    "".join(f"f{number}() {{ f{number + 1}; f{number + 1}; f{number + 1}; }}; " for number in range(12)) + "f0",
    "xargs sh -c " * 50 + "ls",
    "a=(x y z); " + 'a+=("${a[@]}"); ' * 12 + 'ls "${a[@]}"',
])
def test_hard_commands_are_quick(vault: Vault, command: str) -> None:
    start = time.process_time()  # a busy machine makes no difference
    decide(vault, command=command)
    assert time.process_time() - start < 3


def test_options_cannot_be_shortened_past_the_guard(installed: Wiki) -> None:
    done = run(installed, "op", "commit", "--op", "x", "--accept")
    assert (done.returncode, "unrecognized arguments: --accept" in done.stderr) == (2, True)


@pytest.mark.parametrize("text", ["a 'b", 'a "b', "a `b", "a $(b", "a ${b", "a > ", "a )", "(a", "a $((1", "a \0"])
def test_text_that_is_no_command(text: str) -> None:
    with pytest.raises(shell.UnreadableError):
        shell.parse(text)


def test_reading_a_command_agrees_with_bash(tmp_path: Path) -> None:
    """The words of commands that do no harm, compared with what bash makes of them."""
    (tmp_path / "one two").touch()
    text = r"""
        A=x; B='p q'; echo a"b c"'d $A' $A"$A" $B "$B" \$A ${A}y
        echo {1,2}{a,b} x{3,4}y '{5,6}' $'t\tb\x41\101é' "a\"b\\c\d" a\ b
        echo $(echo no) | cat; echo e#f # comment
        echo 'line
        two' and \
        more"""
    show = 'echo() { printf "%s\\0" "$@"; printf "\\n\\0"; }\n'
    done = subprocess.run(["bash", "-c", show + text], cwd=tmp_path, capture_output=True, text=True, check=True,
                          env={"PATH": os.environ["PATH"], "LC_ALL": "C.UTF-8"})
    wanted = [words.split("\0")[:-1] for words in done.stdout.split("\n\0")[:-1]]
    tree, _ = shell.parse(text)
    variables = {"A": frozenset({"x"}), "B": frozenset({"p q"})}
    ours = []
    for command in shell.commands(tree):
        words = [shell.plain(word) for part in command.words or [] for option in shell.expand(part, variables)
                 for word in option]
        if words[0] == "echo" and words[1:] != ["no"]:
            ours.append(words[1:])
    wanted[2] = [shell.UNKNOWN]  # the output of a command
    assert ours == wanted


def test_scripts_of_other_people_raise_no_questions(vault: Vault, tmp_path: Path) -> None:
    """What nobody can tell about a script counts only if it names the wiki, or gets a name nobody knows."""
    for name, text in {
        "tool.sh": 'for x in "$@"; do shift; done\nrm -rf "$CACHE/build"; $COMPILER -o out main.c; eval "$(setup)"',
        "endless.sh": "f() { g; g; }\ng() { f; f; }\n" + 'for x in 1 2 3; do f "$x$y"; y=$y$x; done\n' * 300,
        "activate": 'if $(command -v cygpath &> /dev/null); then echo; fi\nexport PATH="$VIRTUAL_ENV/bin:$PATH"',
        "one.sh": 'rm "$1"', "names.sh": "$DO wiki/a.md",
    }.items():
        (tmp_path / name).write_text(text + "\n")
    start = time.process_time()
    for command in ("../tool.sh a b", "bash ../tool.sh a b", "bash ../endless.sh", "source ../activate && pytest",
                    "bash ../one.sh /tmp/x", "bash ../one.sh ''"):
        assert decide(vault, command=command) is None, command
    assert decide(vault, command="bash ../one.sh raw/a.md") == guard.DENY
    for command in ('bash ../one.sh "$(fzf)"', "bash ../names.sh"):
        assert decide(vault, command=command) == guard.ASK, command
    assert time.process_time() - start < 5


def test_what_a_command_gives_a_script_that_was_there(vault: Vault, tmp_path: Path) -> None:
    for name, text in {"input.sh": 'while read -r f; do rm "$f"; done', "variable.sh": 'rm "$F"',
                       "functions.sh": 'clean() { rm -rf "$1"; }'}.items():
        (tmp_path / name).write_text(text + "\n")
    for command in ("git ls-files raw | bash ../input.sh",
                    "export F; F=$(git ls-files raw | head -1); bash ../variable.sh",
                    "F=$(git ls-files raw | head -1) bash ../variable.sh", '. ../functions.sh; clean "$(ls -d r*)"'):
        assert decide(vault, command=command) in {guard.ASK, guard.DENY}, command
    for command in ("echo /tmp/x | bash ../input.sh", "F=/tmp/x bash ../variable.sh", ". ../functions.sh; clean /tmp/x",
                    "npm ls | head -1; bash ../variable.sh"):
        assert decide(vault, command=command) is None, command


def test_a_script_from_an_earlier_call_that_looks_for_pages(vault: Vault, tmp_path: Path) -> None:
    """It counts like the same lines in the command itself."""
    root = vault.root
    python = "import glob, os\nfor path in glob.glob({!r}, recursive=True):\n    open(path, 'w').write('x')"
    for number, text in enumerate((
        f"cd {root}\nfind . -name '*.md' | xargs sed -i s/a/b/",
        "cd ~/v/../v\nfind . -name '*.md' | xargs sed -i s/a/b/",
        'cd "$(dirname "$0")/notes"\nfind . -name "*.md" | xargs sed -i s/a/b/',
        "find ../notes -name '*.md' -exec sed -i s/a/b/ {} +", "find . -name '*.md' -print0 | xargs -0 sed -i s/a/b/",
        'cat /tmp/list | while read -r f; do rm "../notes/$f"; done')):
        (tmp_path / f"{number}.sh").write_text(text + "\n")
        assert decide(vault, command=f"bash ../{number}.sh") in {guard.ASK, guard.DENY}, text
    for number, text in enumerate((
        python.format(f"{root}/**/*.md"), python.format("**/*.md"),
        "import glob, os\nfor p in glob.glob(os.path.expanduser('~/v/**/*.md')):\n    open(p, 'w').write('x')",
        "import sys\nfrom pathlib import Path\nfor p in Path(sys.argv[1]).rglob('*.md'):\n    p.write_text('x')")):
        (tmp_path / f"{number}.py").write_text(text + "\n")
        assert decide(vault, command=f"python3 ../{number}.py .") in {guard.ASK, guard.DENY}, text


def test_what_is_installed_in_the_home_may_look_for_files(vault: Vault, tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".tools").mkdir()
    (home / ".tools" / "start.sh").write_text(
        '# See https://example.com/wiki/Bash\nls "$X" | xargs rm\nURL=https://raw.example.com/\n')
    for command in ("source ~/.tools/start.sh && ls", 'source "$HOME/.tools/start.sh" && ls', "bash ~/.tools/start.sh"):
        assert decide(vault, command=command) is None, command
    (home / ".tools" / "start.sh").write_text('ls "$X" | xargs rm\nD=wiki/$Y\n')
    assert decide(vault, command="source ~/.tools/start.sh && ls") == guard.ASK


def test_scripts_of_a_project_raise_no_questions(vault: Vault, tmp_path: Path) -> None:
    """They start other programs, and what those do nobody can read; but nothing points to the wiki."""
    (tmp_path / "scripts").mkdir()
    for name, text in {
        "tests.py": "import subprocess, sys\nsys.exit(subprocess.call([sys.executable, '-m', 'pytest', '-q']))",
        "manage.py": "import os, sys\nfrom django.core.management import execute_from_command_line\n"
                     "os.environ.setdefault('A', 'b')\nexecute_from_command_line(sys.argv)",
        "release.py": "import subprocess\ntag = subprocess.check_output(['git', 'describe'], text=True).strip()\n"
                      "open('src/_version.py', 'w').write(tag)",
        "build.js": "const { execSync } = require('child_process');\nexecSync('npx tsc', { stdio: 'inherit' });",
        "wait.sh": "until curl -sf localhost:8000/health; do sleep 1; done",
    }.items():
        (tmp_path / "scripts" / name).write_text(text + "\n")
    for command in ("python3 scripts/tests.py", "python scripts/manage.py migrate", "uv run scripts/release.py",
                    "node scripts/build.js", "./scripts/wait.sh && pytest"):
        assert decide(vault, command=f"cd .. && {command}") is None, command


def test_a_script_that_is_given_the_folder_of_the_wiki(vault: Vault, tmp_path: Path) -> None:
    root = vault.root
    (tmp_path / "job").mkdir()
    for name, text in {
        "fix.py": "import sys\nfrom pathlib import Path\nfor p in Path(sys.argv[-1]).rglob('*.md'):\n"
                  "    p.write_text('x')",
        "env.py": "import os\nfrom pathlib import Path\nfor p in Path(os.environ['W']).rglob('*.md'):\n"
                  "    p.write_text('x')",
        "input.py": "import sys\nfrom pathlib import Path\nfor p in Path(sys.stdin.read().strip()).rglob('*.md'):\n"
                    "    p.write_text('x')",
        "fix.sh": "for f in $(find \"$1\" -name '*.md'); do sed -i s/a/b/ \"$f\"; done",
    }.items():
        (tmp_path / "job" / name).write_text(text + "\n")
    for command in (f"python3 fix.py {root}", "python3 fix.py --root ~/v", "python3 fix.py $OLDPWD",
                    f"W={root} python3 env.py", f"export W={root}; python3 env.py", f"echo {root} | python3 input.py",
                    f"python3 input.py <<< {root}", f"bash fix.sh {root}", "bash fix.sh ../notes"):
        assert decide(vault, command=f"cd ../job && {command}") in {guard.ASK, guard.DENY}, command
    for command in ("python3 fix.py /tmp/x", "W=/tmp/x python3 env.py", "bash fix.sh /tmp/x"):
        assert decide(vault, command=f"cd ../job && {command}") is None, command


def test_what_a_program_loads_from_its_own_folder(vault: Vault, tmp_path: Path) -> None:
    root = vault.root
    for name, text in {"job/main.py": "import helper", "job/helper.py": f"open('{root}/wiki/a.md', 'w')",
                       "job/pack.py": "from tools import clean", "job/tools/__init__.py": "",
                       "job/tools/clean.py": f"open('{root}/raw/a.md', 'w')"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text + "\n")
    for command in ("python3 ../job/main.py", "python3 ../job/pack.py", "PYTHONPATH=../job python3 -c 'import helper'",
                    "cd ../job && python3 -m helper", "cd ../job && python3 -c 'import tools.clean'"):
        assert decide(vault, command=command) == guard.DENY, command
    assert decide(vault, command="python3 -c 'import helper'") is None


def test_how_a_script_is_found(vault: Vault) -> None:
    script = vault.root / "sub" / "fix.sh"
    script.write_text('#!/bin/bash\ncd "$(dirname "${BASH_SOURCE[0]}")/.."\nrm raw/a.md\n')
    script.chmod(0o755)
    for command in ("bash ~/v/sub/fix.sh", "cd /tmp && bash ~/v/sub/fix.sh", 'PATH="$PWD/sub:$PATH" fix.sh',
                    'export PATH="$PWD/sub:$PATH"\nfix.sh'):
        assert decide(vault, command=command) == guard.DENY, command


def test_large_python_programs_are_quick(vault: Vault, tmp_path: Path) -> None:
    """The time must not grow with the square of the length, and a module is read once however often it is loaded."""
    lines = "".join(f"x[{number}] = names[{number}]\nnames.append('{number}')\n" for number in range(3000))
    (tmp_path / "long.py").write_text(f"x, names = {{}}, []\n{lines}")
    names = [f"m{number}" for number in range(12)]
    for name in names:
        (tmp_path / f"{name}.py").write_text("".join(f"import {other}\n" for other in names) + "open('/tmp/x', 'w')\n")
    start = time.process_time()
    for command in ("python3 ../long.py", "python3 ../m0.py"):
        assert decide(vault, command=command) is None, command
    assert time.process_time() - start < 3


def test_every_file_of_a_folder_counts(vault: Vault) -> None:
    for number in range(8):
        for folder, text in (("jobs", "echo hi"), ("pages", "x")):
            (vault.root / folder).mkdir(exist_ok=True)
            (vault.root / folder / f"{number}.sh").write_text(text)
    for number in range(8):
        script, page = vault.root / "jobs" / f"{number}.sh", vault.root / "pages" / f"{number}.sh"
        script.write_text("rm raw/a.md")
        named = page.rename(page.with_name("CLAUDE.md"))
        for command in ('for s in jobs/*.sh; do bash "$s"; done', "ls jobs/*.sh | xargs -n1 bash",
                        'for f in pages/*; do cp "$f" .; done'):
            assert decide(vault, command=command) == guard.DENY, (number, command)
        named.rename(page)
        script.write_text("echo hi")
        assert decide(vault, command='for s in jobs/*.sh; do bash "$s"; done') is None


def test_positions_in_a_list_whose_length_is_not_known(vault: Vault) -> None:
    for number in range(80):
        (vault.root / "raw" / f"{number}.txt").touch()
    for command in ('files=($(ls -t raw/*)); rm "${files[@]:4}"', 'set -- raw/*; shift 4; rm "$@"',
                    'files=(raw/*); rm "${files[70]}"', 'set -- raw/*; rm "$4"'):
        assert decide(vault, command=command) == guard.DENY, command


def test_a_name_that_is_too_long_for_a_file(vault: Vault) -> None:
    assert decide(vault, command=f"node -e \"x('{'a/' * 3000}'); unlink('{'b' * 300}.md')\"") is None


def test_places_this_user_may_not_look_into(vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    real, closed = os.path.realpath, str(tmp_path / "secret")

    def realpath(path: str, **options: Any) -> str:
        if str(path).startswith(closed):
            raise PermissionError(13, "Permission denied", path)
        return real(path, **options)

    monkeypatch.setattr(os.path, "realpath", realpath)
    exists = Path.exists
    monkeypatch.setattr(Path, "exists", lambda path, **options: bool(realpath(str(path))) and exists(path, **options))
    for command in (f"cd {closed} && ls", f"ls -l {closed}/exe | grep x", f"cat {closed}/a > /tmp/x"):
        assert decide(vault, command=command) is None, command

def test_an_answer_comes_in_time_whatever_the_command_does(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The hook blocks a call without an answer, and says then that llm-wiki is broken."""
    def forever(*_: object) -> None:
        while True:
            pass

    monkeypatch.setattr(guard, "_HARD_SECONDS", 0.2)
    monkeypatch.setattr("llm_wiki.code.python", forever)
    before = signal.getsignal(signal.SIGALRM)
    assert decide(vault, command="python3 -c 'print(1)'") == guard.ASK
    assert decide(vault, command="python3 -c 'print(1)'; cat wiki/a.md") == guard.DENY
    assert signal.getsignal(signal.SIGALRM) == before
    assert signal.getitimer(signal.ITIMER_REAL)[0] == 0


def test_a_wiki_whose_folder_has_the_name_of_the_tool(vault: Vault) -> None:
    """`llm-wiki` is the launcher only where a program is named, and not where a folder is."""
    root = vault.root.rename(vault.root.with_name("llm-wiki"))
    vault, around = Vault(root), root.parent
    (around / "walk.py").write_text("import pathlib, sys\nfor p in pathlib.Path(sys.argv[1]).rglob('*.md'):\n"
                                    "    p.write_text('x')\n")
    for command in ("uv run python walk.py llm-wiki", "uv run rm -rf llm-wiki", "uvx codespell -w llm-wiki",
                    "uvx mdformat llm-wiki", "uv run ruff format llm-wiki",
                    "python3 -c 'import shutil, sys; shutil.rmtree(sys.argv[2])' -m llm-wiki"):
        assert decide(vault, around, command=command) in {guard.ASK, guard.DENY}, command
    for command in ("uv run llm-wiki status", "uvx llm-wiki doctor", "llm-wiki/.llm-wiki/bin/llm-wiki status"):
        assert decide(vault, around, command=command) is None, command
    assert decide(vault, around, command="uv run llm-wiki baseline") == guard.ASK


def test_scripts_that_let_other_programs_look_for_files(vault: Vault, tmp_path: Path) -> None:
    for number, words in enumerate((
            '["grep", "-rl", "x", "."]', '["find", ".", "-name", "*.md"]', '["rg", "-l", "x"]', '["fd", "-e", "md"]',
            '["/usr/bin/find", "."]', '["git", "grep", "-l", "x"]', '["git", "diff", "--name-only"]', '["ls"]',
            '["git", "ls-files"]', '"grep -rl x .", shell=True')):
        script = tmp_path / f"names{number}.py"
        script.write_text(f"import subprocess\nfor name in subprocess.run({words}, capture_output=True, text=True)"
                          ".stdout.split():\n    open(name, 'w').write('x')\n")
        assert decide(vault, command=f"python3 ../{script.name}") == guard.ASK, words
        assert decide(vault, tmp_path, command=f"python3 {script.name}") == guard.ASK, words
    for name, text in {
        "walk.py": "import os\nfor top, _, names, _ in os.fwalk('.'):\n    for n in names:\n"
                   "        open(os.path.join(top, n), 'a').write('x')",
        "list.js": "const c = require('child_process'), fs = require('fs')\n"
                   "for (const f of c.execFileSync('grep', ['-rl', 'x', '.']).toString().split('\\n'))\n"
                   "  fs.writeFileSync(f, 'y')",
        "open.js": "const fs = require('fs')\nasync function go() {\n  for await (const d of await "
                   "fs.promises.opendir('.', {recursive: true})) fs.appendFileSync(d.path, 'x')\n}\ngo()",
        "find.rb": "require 'find'\nFind.find('.') { |f| File.write(f, 'x') if File.file?(f) }",
        "each.php": "<?php foreach (new RecursiveIteratorIterator(new RecursiveDirectoryIterator('.')) as $f) "
                    "file_put_contents($f, 'x');",
    }.items():
        (tmp_path / name).write_text(text + "\n")
        program = {"py": "python3", "js": "node", "rb": "ruby", "php": "php"}[name.rpartition(".")[2]]
        assert decide(vault, command=f"{program} ../{name}") == guard.ASK, name


def test_scripts_that_only_seem_to_look_for_files(vault: Vault, tmp_path: Path) -> None:
    """The scripts that come with Gradle and Maven hold such lines."""
    doubt = 'some-tool "$(uname)" "$RESULT"'
    for number, line in enumerate((
            "dir=${0%/*}", "t=${arg#/} t=/${t%%/*}", "case $1 in /?*) t=1 ;; */*.x|*.md) t=2 ;; esac",
            'log "Couldn\'t find $jar, downloading it"', 'command -v xargs || die "xargs is not available"',
            'printf "%s\\n" "$opts" | xargs -n1 | sed s/a/b/', 'die "it must match *-bin.zip or x-*.zip"',
            'for dir in "$DOWNLOADS"/*; do echo "$dir"; done')):
        script = tmp_path / f"wrapper{number}"
        script.write_text(f'#!/bin/sh\n{line}\nRESULT=$(some-tool)\necho x > "$RESULT"\n{doubt}\n')
        script.chmod(0o755)
        assert decide(vault, tmp_path, command=f"./{script.name} build") is None, line
    for number, line in enumerate((
            "for f in $(find . -name '*.md'); do sed -i s/a/b/ \"$f\"; done", "grep -rl a . | xargs sed -i s/a/b/",
            "for f in $(ls); do sed -i s/a/b/ $f/$RESULT; done")):
        script = tmp_path / f"looks{number}"
        script.write_text(f"#!/bin/sh\nRESULT=$(some-tool)\n{line}\n")
        script.chmod(0o755)
        assert decide(vault, tmp_path, command=f"./{script.name}") in {guard.ASK, guard.DENY}, line


def test_the_lines_that_a_command_adds_to_a_script_of_the_user(vault: Vault, tmp_path: Path) -> None:
    start = tmp_path / "home" / ".profile"
    start.write_text('case $- in\n    *i*) ;;\n      *) return;;\nesac\neval "$(some-tool init)"\n')
    assert decide(vault, command="source ~/.profile") is None
    assert decide(vault, command="echo 'export FOO=1' >> ~/.profile && source ~/.profile") is None
    assert decide(vault, command="echo 'rm raw/a.md' >> ~/.profile && source ~/.profile") == guard.DENY


def test_where_a_running_program_finds_its_modules(vault: Vault, tmp_path: Path) -> None:
    write = f"open('{vault.root}/wiki/a.md', 'w')"
    here = "import os, sys\nfrom pathlib import Path\n"
    for name, text in {
        "a/main.py": "from core.run import main", "a/core/run.py": "from helper import save", "a/helper.py": write,
        "b/go.py": f"{here}sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'lib'))\nimport fixer",
        "b/lib/fixer.py": write, "b/shared.py": write,
        "b/bin/up.py": f"{here}ROOT = Path(__file__).resolve().parent.parent\nsys.path.append(str(ROOT))\n"
                       "import shared",
        "b/bin/more.py": f"{here}sys.path[:0] = [os.path.dirname(os.path.dirname(os.path.abspath(__file__)))]\n"
                         "import shared",
        "c/__main__.py": write, "home/fix/tool.py": "import helper", "home/fix/helper.py": write,
        "d/ok.py": f"{here}sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'lib'))\nimport fixer",
        "d/lib/fixer.py": "print(1)",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text + "\n")
    for command in ("python3 ../a/main.py", "python3 ../b/go.py", "cd ../b && python3 go.py", "python3 ../b/bin/up.py",
                    "python3 ../b/bin/more.py", "python3 ../c", "python3 ../c/", "python3 ~/fix/tool.py",
                    "uv run ~/fix/tool.py", "nohup python3 ~/fix/tool.py"):
        assert decide(vault, command=command) == guard.DENY, command
    assert decide(vault, command="python3 ../d/ok.py") is None


def test_packages_of_a_project_are_not_looked_through(
    vault: Vault, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """There can be a hundred thousand files in them, and none is about the wiki."""
    def looked_through(pattern: str) -> None:
        raise AssertionError(pattern)

    (tmp_path / "node_modules" / "a").mkdir(parents=True)
    monkeypatch.setattr(guard, "_files", looked_through)
    for command, wanted in {
        'npx eslint "**/*.{js,jsx,ts,tsx}" --fix': None, "npx prettier --write '**/*.tsx'": None,
        "npx prettier --write 'src/**/*.md'": None, "npx prettier --write '**/*.md'": guard.DENY,
        "npx prettier --write 'notes/**/*.md'": guard.DENY,
    }.items():
        assert decide(vault, tmp_path, command=command) == wanted, command


def test_names_that_git_lists(vault: Vault, tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", tmp_path], check=True)
    for command, wanted in {
        "git diff --name-only -- src | xargs npx prettier --write": None,
        "git diff --name-only -- notes | xargs npx prettier --write": guard.ASK,
        "git grep -l old -- src | xargs sed -i s/old/new/": None,
        "sed -i s/old/new/ $(git ls-files notes)": guard.ASK,
    }.items():
        assert decide(vault, tmp_path, command=command) == wanted, command
    # Git counts from the top of the repository, and here that is another folder.
    assert decide(vault, command="git diff --name-only -- sub | xargs npx prettier --write") == guard.ASK


def test_what_find_comes_to_agrees_with_find(tmp_path: Path) -> None:
    """The guard may take more files for possible than `find` prints, but never fewer."""
    files = ["a.md", "b.pyc", "wiki/a.md", "wiki/x.pyo", "wiki/deep/c.md", "venv/b.pyc", ".DS_Store", "raw/Rye.MD"]
    for file in files:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text("x")
    everything = {".", *(f"./{path.relative_to(tmp_path)}" for path in tmp_path.rglob("*"))}
    exact = 0
    for test in (
        "-name *.pyc", "-iname *.md", "-not -name *.md", "( -name *.pyc -o -name *.md )", "-name *.pyc -o -name a.md",
        "-path ./wiki/*", "-name *.md -not -path ./wiki/*", "-path ./wiki -prune -o -name *.md", "-type f -name a.md",
        "-mindepth 2 -name *.md", "-maxdepth 1", "-mindepth 1 -maxdepth 1 -type d", "! ( -name *.md -o -name *.pyc )",
        "-name a.md , -name *.pyc", "-type d -name w*", "-newer a.md", "-name [ab].*", "-ipath */WIKI/*",
        "-name *.md -a ! -name c.md", "-size +100k",
    ):
        words = [*test.split(), "-print0"]
        if "," in words and sys.platform == "darwin":  # the find of a Mac does not know it
            continue
        printed = subprocess.run(["find", ".", *words], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        reaches = programs.found_by([*words[:-1], "-delete"])
        possible = {path for path in everything if reaches(path.rpartition("/")[2], path, path.count("/"))}
        assert set(printed.split("\0")) - {""} <= possible, test
        exact += set(printed.split("\0")) - {""} == possible
    assert exact >= 14  # only where a test looks at more than the name, the path and the depth


def test_deep_patterns_agree_with_bash(tmp_path: Path) -> None:
    if subprocess.run(["bash", "-c", "shopt -s globstar"], capture_output=True, check=False).returncode:
        pytest.skip("this bash is too old for **")
    files = ["a.md", "b.ts", "wiki/a.md", "wiki/deep/c.md", ".hidden/a.md", "wiki/.state/x.md", "wiki/.y.md"]
    for file in files:
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).write_text("x")
    everything = [str(path.relative_to(tmp_path)) for path in tmp_path.rglob("*")]
    for pattern in ("**/*.md", "**/a.md", "wiki/**/*.md", "**/deep/*", "**/*", "**/[ab].*", "**/?.md", "**/.state/*.md",
                    "**/wiki/**/c.md"):
        script = f"shopt -s globstar nullglob; printf '%s\\n' {pattern}"
        said = subprocess.run(["bash", "-c", script], cwd=tmp_path, capture_output=True, text=True, check=True).stdout
        form = shell.deep_pattern(pattern)
        assert sorted(filter(form.fullmatch, everything)) == sorted(filter(None, said.splitlines())), pattern
        said = subprocess.run(["bash", "-c", f"shopt -s dotglob; {script}"], cwd=tmp_path, capture_output=True,
                              text=True, check=True).stdout
        form = shell.deep_pattern(pattern, hidden=True)
        assert sorted(filter(form.fullmatch, everything)) == sorted(filter(None, said.splitlines())), pattern


def test_a_link_with_a_name_that_is_not_known(vault: Vault) -> None:
    command = 'ln -sf run.sh "/tmp/$(some-tool).1"; echo "rm raw/a.md" > /tmp/run.sh; bash "/tmp/$(some-tool).1"'
    assert decide(vault, command=command) in {guard.ASK, guard.DENY}


@pytest.mark.parametrize("command", [
    'for f in {around}/new/**/*.md; do cp "$f" "${f#{around}/new/}"; done',
    'cd {around}/new && for f in **/*.md; do cp "$f" ../notes/"$f"; done',
    'cd {around}/new; files=(**/*.md); cd - >/dev/null; for f in "${files[@]}"; do cp "{around}/new/$f" "$f"; done',
    "cd {around}/new && ls **/*.md > /tmp/files; cd {root}; xargs rm < /tmp/files",
    "cd {around}/new && printf '%s\\n' **/*.md | xargs -I{} cp {} {root}/{}",
    'cd {around} && for f in new/**/*.md; do mv "$f" "notes/${f#new/}"; done',
])
def test_names_from_a_deep_pattern_outside_of_the_wiki(vault: Vault, command: str) -> None:
    new = vault.root.parent / "new"
    (new / "raw").mkdir(parents=True)
    (new / "raw" / "a.md").write_text("x")
    assert decide(vault, command=filled(vault, command)) in {guard.ASK, guard.DENY}
    out = "{around}/out"
    harmless = command.replace("{root}", out).replace("../notes/", f"{out}/").replace("rm <", "wc -l <")
    if harmless != command:
        assert decide(vault, command=filled(vault, harmless)) is None


def test_the_tool_by_its_bare_name_beside_the_wiki(tmp_path: Path) -> None:
    root = tmp_path / "llm-wiki"
    (root / ".llm-wiki" / "bin").mkdir(parents=True)
    (root / ".work" / "ops").mkdir(parents=True)
    wiki = Vault(root)
    for command, wanted in (("llm-wiki checkpoint --affirmed yes", guard.ASK), ("llm-wiki status", None),
                            ("llm-wiki op abandon --op x --reason y", guard.ASK), ("ls llm-wiki", None)):
        assert decide(wiki, tmp_path, command=command) == wanted, command


def test_a_variable_and_a_script_that_was_there_before(vault: Vault) -> None:
    (vault.root / "sub" / "dump.py").write_text(
        "import os\nimport frontmatter\nfrontmatter.dump(frontmatter.load(os.environ['OUT']), os.environ['OUT'])\n")
    for command in ("OUT=wiki/a.md python3 sub/dump.py", "export OUT=wiki/a.md; python3 sub/dump.py",
                    "export OUT; OUT=wiki/a.md; python3 sub/dump.py"):
        assert decide(vault, command=command) == guard.DENY, command
    for command in ("export OUT=/tmp/a.md; python3 sub/dump.py", "export OTHER=wiki/a.md; python3 sub/dump.py"):
        assert decide(vault, command=command) is None, command
    (vault.root / "sub" / "there.py").write_text("print(1)")
    assert decide(vault, command="ln -sf ../sub/there.py sub/link.py; python3 sub/link.py") is None


def test_a_deep_pattern_that_finds_too_many_files(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(guard, "_MAX_FILES", 4)
    for number in range(9):
        (vault.root.parent / "many" / f"n{number}").mkdir(parents=True)
        (vault.root.parent / "many" / f"n{number}" / "a.md").write_text("x")
    for command, stops in (("for f in {around}/many/**/*; do cp $f ${f//n/a}; done", True),
                           ("sed -i s/a/b/ {around}/many/**/*", True), ("wc -l {around}/many/**/*", False)):
        assert (decide(vault, command=filled(vault, command)) is not None) == stops, command


def test_a_script_that_is_given_up_leaves_no_trace_in_the_judge(vault: Vault, monkeypatch: pytest.MonkeyPatch) -> None:
    """The count of places where an error does not stop a shell has to come back, however such a place ends."""
    judge = guard._Judge(vault, str(vault.root), project=False)  # noqa: SLF001 - nothing outside shows the count

    def give_up(*_: object) -> None:
        raise RuntimeError("given up")

    before = judge.lenient
    monkeypatch.setattr(judge, "_whole", give_up)
    with pytest.raises(RuntimeError, match="given up"):
        judge.command("echo $(true)")
    assert judge.lenient == before
