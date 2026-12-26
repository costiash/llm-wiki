import sys

from llm_wiki import hook

if sys.argv[1:] in (["guard"], ["guard", "--project"]):
    sys.exit(hook.run(project=len(sys.argv) > 2))
if sys.argv[1:] == ["guard", "--after"]:
    sys.exit(hook.after())

from llm_wiki.cli import main

sys.exit(main(is_program=True))
