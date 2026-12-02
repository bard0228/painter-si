"""
Colab Launcher 靜態與修補邏輯回歸測試：
確保 colab_launcher.ipynb 具備 PuLID Flux 必要依賴、ComfyUI v0.18+ 相容性修補與啟動節點健檢。
"""

import ast
import json
import re
import tempfile
import unittest
from pathlib import Path

NOTEBOOK_PATH = Path(__file__).resolve().parents[1] / "colab_launcher.ipynb"


def _load_notebook_cells() -> list[dict]:
    data = json.loads(NOTEBOOK_PATH.read_text(encoding="utf-8"))
    return data["cells"]


def _cell_source(cell: dict) -> str:
    src = cell.get("source", "")
    return "".join(src) if isinstance(src, list) else str(src)


def _find_comfy_cell(cells: list[dict]) -> str:
    for cell in cells:
        if cell.get("cell_type") == "code":
            text = _cell_source(cell)
            if "ComfyUI_PuLID_Flux_ll" in text:
                return text
    raise AssertionError("找不到包含 ComfyUI_PuLID_Flux_ll 的 Cell")


def _strip_colab_magics(code: str) -> str:
    cleaned = []
    for line in code.splitlines():
        if re.match(r"^\s*[!%]", line):
            cleaned.append(f"# {line}")
        else:
            cleaned.append(line)
    return "\n".join(cleaned)


class TestColabLauncher(unittest.TestCase):
    def test_all_code_cells_valid_python_syntax(self) -> None:
        cells = _load_notebook_cells()
        code_cells = [c for c in cells if c.get("cell_type") == "code"]
        self.assertGreaterEqual(len(code_cells), 4)
        for idx, cell in enumerate(code_cells):
            cleaned = _strip_colab_magics(_cell_source(cell))
            try:
                ast.parse(cleaned)
            except SyntaxError as exc:
                self.fail(f"Cell #{idx} Python 語法錯誤: {exc}")

    def test_pulid_facenet_dependency_installed(self) -> None:
        cell_text = _find_comfy_cell(_load_notebook_cells())
        self.assertIn(
            "facenet-pytorch --no-deps",
            cell_text,
            "Cell 3 必須安裝 facenet-pytorch --no-deps，否則 ComfyUI_PuLID_Flux_ll 匯入失敗導致 PulidFluxModelLoader 找不到",
        )

    def test_pulid_comfyui_v018_compat_patch_present_and_idempotent(self) -> None:
        cell_text = _find_comfy_cell(_load_notebook_cells())
        self.assertIn(
            'input_args.get("transformer_options")',
            cell_text,
            "Cell 3 必須修補 PulidFluxHook.py 以相容 ComfyUI v0.18+ 的 transformer_options 傳遞位置",
        )
        self.assertIn(
            "pulid_outer_sample_wrappers_with_override",
            cell_text,
            "Cell 3 必須修補 pulidflux.py 移除舊版 forward_orig 覆寫以相容 ComfyUI v0.18+",
        )

        # 從 Cell 3 抽出 patch_pulid_flux_compat 函式並在模擬檔上實測冪等性
        cleaned = _strip_colab_magics(cell_text)
        tree = ast.parse(cleaned)
        func_node = next(
            (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "patch_pulid_flux_compat"),
            None,
        )
        self.assertIsNotNone(func_node, "Cell 3 應定義可獨立測試的 patch_pulid_flux_compat(pulid_dir) 函式")

        mod = ast.Module(body=[func_node], type_ignores=[])
        ns: dict = {}
        exec(compile(mod, "<colab_cell_3>", "exec"), ns)
        patch_fn = ns["patch_pulid_flux_compat"]

        with tempfile.TemporaryDirectory() as tmp:
            pdir = Path(tmp)
            hook_file = pdir / "PulidFluxHook.py"
            pulid_file = pdir / "pulidflux.py"
            hook_file.write_text(
                'class DitDoubleBlockReplace:\n'
                '    def __call__(self, input_args, extra_options):\n'
                '        transformer_options = extra_options["transformer_options"]\n',
                encoding="utf-8",
            )
            pulid_file.write_text(
                'from facenet_pytorch import MTCNN, InceptionResnetV1\n'
                'model.add_wrapper_with_key(WrappersMP.OUTER_SAMPLE, name, pulid_outer_sample_wrappers_with_override)\n',
                encoding="utf-8",
            )

            # 連續執行兩次驗證修補效果與冪等性
            patch_fn(str(pdir))
            first_hook = hook_file.read_text(encoding="utf-8")
            first_pulid = pulid_file.read_text(encoding="utf-8")
            patch_fn(str(pdir))
            second_hook = hook_file.read_text(encoding="utf-8")
            second_pulid = pulid_file.read_text(encoding="utf-8")

            self.assertEqual(first_hook, second_hook)
            self.assertEqual(first_pulid, second_pulid)
            self.assertIn('input_args.get("transformer_options")', first_hook)
            self.assertNotIn('= extra_options["transformer_options"]', first_hook)
            self.assertNotIn("pulid_outer_sample_wrappers_with_override", first_pulid)
            self.assertIn("pulid_outer_sample_wrappers)", first_pulid)
            self.assertIn("except ImportError:", first_pulid)
            ast.parse(first_hook)
            ast.parse(first_pulid)

    def test_startup_verifies_required_custom_nodes(self) -> None:
        cell_text = _find_comfy_cell(_load_notebook_cells())
        self.assertIn("/object_info", cell_text, "ComfyUI 啟動後應查詢 /object_info 驗證擴充節點是否載入成功")
        for node_name in ("PulidFluxModelLoader", "ApplyPulidFlux", "IPAdapterUnifiedLoaderFaceID"):
            self.assertIn(node_name, cell_text, f"啟動健檢應確認關鍵節點 {node_name} 已註冊")

    def test_cell4_cloudflare_tunnel_retries_and_avoids_pipe_deadlock(self) -> None:
        cells = _load_notebook_cells()
        cell4_text = next(
            (_cell_source(c) for c in cells if c.get("cell_type") == "code" and "BackendGateway" in _cell_source(c)),
            "",
        )
        self.assertTrue(cell4_text, "找不到 Cell 4 (BackendGateway)")
        self.assertIn("cloudflared.log", cell4_text, "cloudflared 應輸出到 log 檔避免 PIPE 滿載卡死並便於除錯")
        self.assertIn("--protocol", cell4_text, "cloudflared 應支援 --protocol http2 重試以避開 Colab QUIC/UDP 阻擋")
        self.assertIn("http2", cell4_text)
        self.assertNotIn("stdout=subprocess.PIPE", cell4_text, "不應使用未持續讀取的 subprocess.PIPE")


if __name__ == "__main__":
    unittest.main()
