"""Tree-sitter parsers, each loaded the first time a file needs it: a call that parses nothing pays nothing, and a
grammar that is missing or too new for this tree-sitter costs its own language only."""
import importlib


class Lazy:
    def __init__(self, module, fn="language"):
        self.module, self.fn, self.parser = module, fn, None

    def parse(self, data):
        if self.parser is None:
            from tree_sitter import Language, Parser
            self.parser = Parser(Language(getattr(importlib.import_module(self.module), self.fn)()))
        return self.parser.parse(data)
