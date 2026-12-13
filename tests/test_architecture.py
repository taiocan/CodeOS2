"""The codeos2 package follows its authoritative architecture (codeos2/architecture.json, CO2-006-A).
Every module is declared, and every intra-package import is an allowed dependency or a named exception."""
import ast
import json
from pathlib import Path
import unittest

import codeos2

PACKAGE = Path(codeos2.__file__).resolve().parent


def module_name(path):
    parts = ("codeos2", *path.relative_to(PACKAGE).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports(path):
    name = module_name(path)
    package = name if path.name == "__init__.py" else name.rpartition(".")[0]
    found = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names if alias.name.split(".")[0] == "codeos2")
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")[:len(package.split(".")) - node.level + 1]
                target = ".".join(base + ([node.module] if node.module else []))
            else:
                target = node.module or ""
            if target.split(".")[0] != "codeos2":
                continue
            for alias in node.names:
                candidate = f"{target}.{alias.name}"
                relative = Path(*candidate.split(".")[1:])
                found.add(candidate if (PACKAGE / relative).with_suffix(".py").is_file()
                          or (PACKAGE / relative / "__init__.py").is_file() else target)
    found.discard(name)
    return found


class Architecture(unittest.TestCase):
    def setUp(self):
        self.architecture = json.loads((PACKAGE / "architecture.json").read_text(encoding="utf-8"))
        self.modules = self.architecture["modules"]
        self.actual = {module_name(path): imports(path) for path in PACKAGE.rglob("*.py")}

    def test_every_module_is_declared_with_its_responsibility(self):
        self.assertEqual(sorted(set(self.actual) - set(self.modules)), [], "undeclared modules")
        for name, module in self.modules.items():
            self.assertTrue(module.get("responsibility"), name)
            for field in ("owns", "interface", "depends_on"):
                self.assertIsInstance(module.get(field), list, f"{name}.{field}")
            self.assertEqual(sorted(set(module["depends_on"]) - set(self.modules)), [], f"{name} depends on undeclared modules")
            if not str(module.get("status", "")).startswith("planned"):
                self.assertIn(name, self.actual, f"{name} is declared but does not exist")

    def test_every_import_is_allowed(self):
        exceptions = {(source, rule["to"]) for rule in self.architecture.get("exceptions", []) for source in rule["from"]}
        forbidden = sorted(f"{source} -> {target}" for source, targets in self.actual.items() for target in targets
                           if target not in self.modules[source]["depends_on"] and (source, target) not in exceptions)
        self.assertEqual(forbidden, [], "imports outside the approved architecture")


if __name__ == "__main__":
    unittest.main()
