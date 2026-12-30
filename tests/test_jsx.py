"""React components: using one in JSX is a call to it."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_agent_paths import run, write  # noqa: E402

FILES = {
    "package.json": '{"name": "ui", "dependencies": {"react": "19"}}',
    "src/avatar.tsx": "export const Avatar = ({ size }: { size: number }) => <img width={size} />;\n",
    "src/ui.tsx": "export function Box(props: any) { return <div>{props.children}</div>; }\n",
    "src/legacy.jsx": "import React from 'react';\nexport class Legacy extends React.Component {\n  save() {}\n  render() { return <button onClick={this.save} />; }\n}\n",
    "src/page.tsx": '''import { Avatar } from "./avatar";
import * as UI from "./ui";
import { Legacy } from "./legacy";

function go() {}

export function Page({ on }: { on: boolean }) {
  return (
    <UI.Box>
      {on && <Avatar size={1} />}
      <Legacy />
      <a onClick={go}>x</a>
    </UI.Box>
  );
}
''',
}


class JsxTest(unittest.TestCase):
    def test_components(self):
        with tempfile.TemporaryDirectory() as root:
            write(root, "", FILES)
            run(root, "index", ".")
            out = run(root, "trace", "page.Page")
            for want in ("Avatar", "ui.Box", "Legacy.render", "Legacy.save", "page.go"):
                self.assertIn(want, out)
            self.assertIn("Page", run(root, "callers", "Avatar"))


if __name__ == "__main__":
    unittest.main()
