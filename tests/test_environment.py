"""Smoke tests for the Phase 0 Python environment (Phase 0, Step 1)."""

import importlib

import pytest

REQUIRED_PACKAGES = ["pydantic", "datasets", "PIL", "weasyprint", "faker"]


@pytest.mark.parametrize("package", REQUIRED_PACKAGES)
def test_required_package_imports(package: str) -> None:
    importlib.import_module(package)


def test_weasyprint_renders_pdf(tmp_path) -> None:
    import weasyprint

    output = tmp_path / "smoke.pdf"
    weasyprint.HTML(string="<h1>WeasyPrint OK</h1>").write_pdf(output)

    assert output.stat().st_size > 0
    assert output.read_bytes().startswith(b"%PDF")
