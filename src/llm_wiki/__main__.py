import sys

from llm_wiki import hook

if sys.argv[1:] in (["guard"], ["guard", "--project"]):
    sys.exit(hook.run(project=len(sys.argv) > 2))

from llm_wiki.cli import main

sys.exit(main(is_program=True))
