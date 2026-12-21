"""
Unit tests for CLIS tools.
"""

import pytest
from pathlib import Path
import tempfile
import os

from clis.tools.filesystem.edit_file import EditFileTool
from clis.tools.filesystem.insert_code import InsertCodeTool
from clis.tools.filesystem.delete_lines import DeleteLinesTool
from clis.tools.filesystem.search_replace import SearchReplaceTool
from clis.tools.filesystem.grep import GrepTool


class TestEditFileTool:
    """Tests for edit_file tool."""
    
    def test_edit_file_basic(self):
        """Test basic file editing."""
        tool = EditFileTool()
        
        # Create temp file
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("Hello World\nFoo Bar\n")
            temp_path = f.name
        
        try:
            # Edit file
            result = tool.execute(
                path=temp_path,
                old_content="Foo Bar",
                new_content="Baz Qux",
                dry_run=False
            )
            
            assert result.success
            assert "edited successfully" in result.output
            
            # Verify content
            with open(temp_path, 'r') as f:
                content = f.read()
            assert "Baz Qux" in content
            assert "Foo Bar" not in content
        
        finally:
            os.unlink(temp_path)
    
    def test_edit_file_dry_run(self):
        """Test dry_run mode doesn't modify file."""
        tool = EditFileTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("Hello World\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                old_content="Hello",
                new_content="Hi",
                dry_run=True
            )
            
            assert result.success
            assert "DRY RUN" in result.output
            
            # Verify file unchanged
            with open(temp_path, 'r') as f:
                content = f.read()
            assert "Hello" in content
            assert "Hi" not in content
        
        finally:
            os.unlink(temp_path)
    
    def test_edit_file_not_unique(self):
        """Test error when old_content is not unique."""
        tool = EditFileTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("Hello\nHello\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                old_content="Hello",
                new_content="Hi",
                dry_run=False
            )
            
            assert not result.success
            assert "more than once" in result.error or "must be unique" in result.error
        
        finally:
            os.unlink(temp_path)

    def test_edit_file_rejects_empty_and_missing(self):
        """Empty spans and missing paths fail before any write."""
        tool = EditFileTool()
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "note.txt"
            target.write_text("alpha\n")
            empty = tool.execute(path=str(target), old_content="", new_content="x")
            assert not empty.success
            assert "empty" in empty.error
            assert target.read_text() == "alpha\n"

            missing = tool.execute(
                path=str(Path(tmpdir) / "missing.txt"),
                old_content="alpha\n",
                new_content="beta\n",
            )
            assert not missing.success
            assert "does not exist" in missing.error

            directory = tool.execute(path=tmpdir, old_content="alpha\n", new_content="beta\n")
            assert not directory.success
            assert "not a file" in directory.error

    def test_edit_file_multiline_and_compact_diff(self):
        """A unique multiline span is replaced, and the result stays a short diff."""
        tool = EditFileTool()
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "sample.txt"
            target.write_text("alpha\nbeta\ngamma\n")
            result = tool.execute(
                path=str(target),
                old_content="beta\ngamma\n",
                new_content="BETA\n",
            )
            assert result.success
            assert target.read_text() == "alpha\nBETA\n"
            assert "edited successfully" in result.output
            assert "=" * 70 not in result.output
            assert "@@" in result.output
            assert len(result.output) < 2000

    def test_edit_file_near_miss_points_at_the_line(self):
        """A whitespace miss names the line that contains the same token."""
        tool = EditFileTool()
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "sample.txt"
            target.write_text("alpha = 1\n")
            result = tool.execute(
                path=str(target),
                old_content="alpha =  1\n",
                new_content="alpha = 2\n",
            )
            assert not result.success
            assert "not found" in result.error
            assert "line 1" in result.error
            assert target.read_text() == "alpha = 1\n"

    def test_edit_file_identical_span_does_not_write(self):
        """Replacing a span with itself leaves the file untouched."""
        tool = EditFileTool()
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "sample.txt"
            target.write_text("same\n")
            result = tool.execute(path=str(target), old_content="same\n", new_content="same\n")
            assert result.success
            assert "No changes" in result.output
            assert target.read_text() == "same\n"


class TestInsertCodeTool:
    """Tests for insert_code tool."""
    
    def test_insert_code_basic(self):
        """Test basic code insertion."""
        tool = InsertCodeTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.py') as f:
            f.write("def hello():\n    pass\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                line_number=2,
                code="    print('test')",
                auto_indent=False,
                dry_run=False
            )
            
            assert result.success
            assert "inserted successfully" in result.output
            
            # Verify content
            with open(temp_path, 'r') as f:
                lines = f.readlines()
            assert len(lines) == 3
            assert "print('test')" in lines[1]
        
        finally:
            os.unlink(temp_path)
    
    def test_insert_code_at_end(self):
        """Test inserting at end of file."""
        tool = InsertCodeTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.py') as f:
            f.write("line1\nline2\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                line_number=-1,  # End of file
                code="line3",
                dry_run=False
            )
            
            assert result.success
            
            with open(temp_path, 'r') as f:
                lines = f.readlines()
            assert len(lines) == 3
        
        finally:
            os.unlink(temp_path)


class TestDeleteLinesTool:
    """Tests for delete_lines tool."""
    
    def test_delete_single_line(self):
        """Test deleting a single line."""
        tool = DeleteLinesTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("line1\nline2\nline3\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                start_line=2,
                end_line=2,
                dry_run=False
            )
            
            assert result.success
            
            with open(temp_path, 'r') as f:
                lines = f.readlines()
            assert len(lines) == 2
            assert "line2" not in ''.join(lines)
        
        finally:
            os.unlink(temp_path)
    
    def test_delete_range(self):
        """Test deleting a range of lines."""
        tool = DeleteLinesTool()
        
        with tempfile.NamedTemporaryFile(mode='w', delete=False, suffix='.txt') as f:
            f.write("line1\nline2\nline3\nline4\n")
            temp_path = f.name
        
        try:
            result = tool.execute(
                path=temp_path,
                start_line=2,
                end_line=3,
                dry_run=False
            )
            
            assert result.success
            
            with open(temp_path, 'r') as f:
                content = f.read()
            assert "line1" in content
            assert "line4" in content
            assert "line2" not in content
            assert "line3" not in content
        
        finally:
            os.unlink(temp_path)


class TestGrepTool:
    """Tests for grep tool."""
    
    def test_grep_literal(self):
        """Test literal pattern search."""
        tool = GrepTool()
        
        # Create test directory
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = Path(tmpdir) / "test.py"
            test_file.write_text("def hello():\n    print('Hello')\n")
            
            result = tool.execute(
                pattern="hello",
                path=tmpdir,
                regex=False,
                ignore_case=False
            )
            
            assert result.success
            assert "hello" in result.output.lower()
    
    def test_grep_regex(self):
        """Test regex pattern search."""
        tool = GrepTool()
        
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = Path(tmpdir) / "test.py"
            test_file.write_text("def func1():\n    pass\ndef func2():\n    pass\n")
            
            result = tool.execute(
                pattern=r"def func\d+",
                path=tmpdir,
                regex=True
            )
            
            assert result.success
            # Should find both functions
            assert "func1" in result.output or "func2" in result.output

    def test_grep_no_match_file_pattern_and_cap(self):
        """No-match, extension filter, result cap, and a bad regex stay explicit."""
        tool = GrepTool()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            (root / "keep.py").write_text("needle\nneedle\nneedle\n")
            (root / "skip.txt").write_text("needle\n")

            missed = tool.execute(pattern="absent", path=tmpdir)
            assert missed.success
            assert "No matches" in missed.output

            filtered = tool.execute(pattern="needle", path=tmpdir, file_pattern="*.py")
            assert filtered.success
            assert "keep.py" in filtered.output
            assert "skip.txt" not in filtered.output

            capped = tool.execute(pattern="needle", path=str(root / "keep.py"), max_results=1)
            assert capped.success
            assert capped.output.count("→") == 1
            assert "limited to 1" in capped.output

            broken = tool.execute(pattern="(", path=tmpdir, regex=True)
            assert not broken.success
            assert "Invalid regex" in broken.error

    def test_grep_skips_gitignored_and_hidden_files(self, tmp_path):
        """Gitignore and hidden paths stay out of native search results."""
        from clis.native import native_available

        if not native_available():
            pytest.skip("native module required for gitignore-aware search")
        root = tmp_path
        (root / ".git").mkdir()
        (root / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        (root / "keep.py").write_text("needle\n", encoding="utf-8")
        (root / "secret.txt").write_text("needle\n", encoding="utf-8")
        hidden = root / ".hidden"
        hidden.mkdir()
        (hidden / "skip.py").write_text("needle\n", encoding="utf-8")

        result = GrepTool().execute(pattern="needle", path=str(root))
        assert result.success
        assert "keep.py" in result.output
        assert "secret.txt" not in result.output
        assert "skip.py" not in result.output

    def test_grep_fallback_skips_gitignored_and_hidden_files(self, tmp_path, monkeypatch):
        monkeypatch.setenv("CLIS_NATIVE", "0")
        from clis.native import reset_native_cache

        reset_native_cache()
        root = tmp_path
        (root / ".git").mkdir()
        (root / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        (root / "keep.py").write_text("needle\n", encoding="utf-8")
        (root / "secret.txt").write_text("needle\n", encoding="utf-8")
        hidden = root / ".hidden"
        hidden.mkdir()
        (hidden / "skip.py").write_text("needle\n", encoding="utf-8")
        subprocess_init = __import__("subprocess").run
        subprocess_init(["git", "init"], cwd=root, check=True, capture_output=True)

        result = GrepTool().execute(pattern="needle", path=str(root))
        reset_native_cache()
        assert result.success
        assert "keep.py" in result.output
        assert "secret.txt" not in result.output
        assert "skip.py" not in result.output


class TestListFilesTool:
    def _tree(self, root: Path) -> None:
        (root / ".git").mkdir()
        (root / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        (root / "keep.py").write_text("print(1)\n", encoding="utf-8")
        (root / "secret.txt").write_text("nope\n", encoding="utf-8")
        hidden = root / ".hidden"
        hidden.mkdir()
        (hidden / "skip.py").write_text("print(2)\n", encoding="utf-8")
        nested = root / "src"
        nested.mkdir()
        (nested / "app.py").write_text("print(3)\n", encoding="utf-8")
        __import__("subprocess").run(["git", "init"], cwd=root, check=True, capture_output=True)

    def test_list_files_skips_ignored_and_hidden(self, tmp_path):
        from clis.tools.builtin import ListFilesTool

        self._tree(tmp_path)
        result = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=True)
        assert result.success
        assert "keep.py" in result.output
        assert "src/app.py" in result.output
        assert "secret.txt" not in result.output
        assert "skip.py" not in result.output

    def test_list_files_fallback_matches_ignore_rules(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        self._tree(tmp_path)
        result = ListFilesTool().execute(path=str(tmp_path), pattern="*.py", recursive=True)
        reset_native_cache()
        assert result.success
        assert "keep.py" in result.output
        assert "src/app.py" in result.output
        assert "skip.py" not in result.output

    def test_list_files_caps_a_long_listing(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool
        from clis.tools.filesystem import walk

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        monkeypatch.setattr(walk, "LIST_FILE_LIMIT", 3)
        for index in range(6):
            (tmp_path / f"f{index}.txt").write_text("x\n", encoding="utf-8")
        result = ListFilesTool().execute(path=str(tmp_path), pattern="*.txt", recursive=False)
        reset_native_cache()
        assert result.success
        assert result.metadata["count"] == 6
        assert result.metadata["shown"] == 3
        assert "Results limited to 3 of 6" in result.output

    def test_list_files_fallback_honors_gitignore_when_not_recursive(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        self._tree(tmp_path)
        result = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=False)
        reset_native_cache()
        assert result.success
        assert "keep.py" in result.output
        assert "secret.txt" not in result.output
        assert "src/app.py" not in result.output

    def test_list_files_fallback_walks_nested_repositories(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        parent = tmp_path / "workspace"
        parent.mkdir()
        (parent / "loose.py").write_text("print(0)\n", encoding="utf-8")
        for name in ("alpha", "beta"):
            repo = parent / name
            repo.mkdir()
            (repo / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
            (repo / "keep.py").write_text("print(1)\n", encoding="utf-8")
            (repo / "secret.txt").write_text("nope\n", encoding="utf-8")
            __import__("subprocess").run(["git", "init"], cwd=repo, check=True, capture_output=True)
        result = ListFilesTool().execute(path=str(parent), pattern="*.py", recursive=True)
        reset_native_cache()
        assert result.success
        assert "loose.py" in result.output
        assert "alpha/keep.py" in result.output
        assert "beta/keep.py" in result.output
        assert "secret.txt" not in result.output

    def test_list_files_fallback_includes_submodule_files(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        child = tmp_path / "child"
        parent = tmp_path / "parent"
        child.mkdir()
        parent.mkdir()
        (child / "mod.py").write_text("print(1)\n", encoding="utf-8")
        git = [
            "git",
            "-c",
            "user.email=clis@example.com",
            "-c",
            "user.name=clis",
            "-c",
            "protocol.file.allow=always",
        ]
        run = __import__("subprocess").run
        run(["git", "init"], cwd=child, check=True, capture_output=True)
        run(git + ["add", "mod.py"], cwd=child, check=True, capture_output=True)
        run(git + ["commit", "-m", "init"], cwd=child, check=True, capture_output=True)
        run(["git", "init"], cwd=parent, check=True, capture_output=True)
        run(
            git + ["submodule", "add", str(child), "vendor/child"],
            cwd=parent,
            check=True,
            capture_output=True,
        )
        result = ListFilesTool().execute(path=str(parent), pattern="*.py", recursive=True)
        reset_native_cache()
        assert result.success
        assert "vendor/child/mod.py" in result.output

    def test_list_files_fallback_skips_tracked_ignored_files(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        (tmp_path / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        (tmp_path / "keep.py").write_text("print(1)\n", encoding="utf-8")
        (tmp_path / "secret.txt").write_text("nope\n", encoding="utf-8")
        git = ["git", "-c", "user.email=clis@example.com", "-c", "user.name=clis"]
        run = __import__("subprocess").run
        run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
        run(git + ["add", "-f", "secret.txt", "keep.py", ".gitignore"], cwd=tmp_path, check=True, capture_output=True)
        result = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=True)
        reset_native_cache()
        assert result.success
        assert "keep.py" in result.output
        assert "secret.txt" not in result.output

    def test_list_files_skips_dependency_dirs_and_symlinks(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ListFilesTool
        from clis.tools.filesystem import walk

        (tmp_path / "keep.py").write_text("print(1)\n", encoding="utf-8")
        dep = tmp_path / "node_modules" / "pkg"
        dep.mkdir(parents=True)
        (dep / "index.js").write_text("export default 1\n", encoding="utf-8")
        (tmp_path / "link.py").symlink_to(tmp_path / "keep.py")

        native = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=True)
        assert native.success
        assert "keep.py" in native.output
        assert "index.js" not in native.output
        assert "link.py" not in native.output

        monkeypatch.setenv("CLIS_NATIVE", "0")
        reset_native_cache()
        fallback = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=True)
        reset_native_cache()
        assert fallback.success
        assert "keep.py" in fallback.output
        assert "index.js" not in fallback.output
        assert "link.py" not in fallback.output

        if walk._case_insensitive(str(tmp_path)):
            assert walk._canonical_names(tmp_path, ["KEEP.py"]) == ["keep.py"]

    def test_native_walk_cache_reuses_and_invalidates(self, tmp_path):
        from clis.native import clear_walk_cache, native_available, walk_cache_hits
        from clis.tools.builtin import ListFilesTool
        from clis.tools.filesystem.grep import GrepTool

        if not native_available():
            pytest.skip("native module required for the walk cache")
        clear_walk_cache()
        (tmp_path / "keep.py").write_text("needle\n", encoding="utf-8")
        listed = ListFilesTool().execute(path=str(tmp_path), pattern="*.py", recursive=True)
        assert listed.success
        assert "keep.py" in listed.output
        assert walk_cache_hits() == 0

        again = ListFilesTool().execute(path=str(tmp_path), pattern="*", recursive=True)
        assert again.success
        assert "keep.py" in again.output
        assert walk_cache_hits() >= 1

        found = GrepTool().execute(pattern="needle", path=str(tmp_path), file_pattern="*.py")
        assert found.success
        assert "keep.py" in found.output
        assert walk_cache_hits() >= 2

        (tmp_path / "added.py").write_text("needle\n", encoding="utf-8")
        refreshed = ListFilesTool().execute(path=str(tmp_path), pattern="*.py", recursive=True)
        assert refreshed.success
        assert "added.py" in refreshed.output
        clear_walk_cache()


class TestSearchReplaceTool:
    """Tests for search_replace tool."""
    
    def test_search_replace_dry_run(self):
        """Test dry_run mode doesn't modify files."""
        tool = SearchReplaceTool()
        
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = Path(tmpdir) / "test.txt"
            test_file.write_text("old text\n")
            
            result = tool.execute(
                pattern="old",
                replacement="new",
                path=str(test_file),
                dry_run=True
            )
            
            assert result.success
            assert "DRY RUN" in result.output
            
            # File should be unchanged
            assert test_file.read_text() == "old text\n"
    
    def test_search_replace_actual(self):
        """Test actual replacement."""
        tool = SearchReplaceTool()
        
        with tempfile.TemporaryDirectory() as tmpdir:
            test_file = Path(tmpdir) / "test.txt"
            test_file.write_text("foo bar baz\n")
            
            result = tool.execute(
                pattern="bar",
                replacement="qux",
                path=str(test_file),
                dry_run=False
            )
            
            assert result.success
            assert test_file.read_text() == "foo qux baz\n"

    def test_search_replace_skips_gitignored_files(self, tmp_path):
        (tmp_path / ".git").mkdir()
        (tmp_path / ".gitignore").write_text("secret.txt\n", encoding="utf-8")
        keep = tmp_path / "keep.py"
        keep.write_text("old value\n", encoding="utf-8")
        secret = tmp_path / "secret.txt"
        secret.write_text("old value\n", encoding="utf-8")
        hidden = tmp_path / ".hidden"
        hidden.mkdir()
        (hidden / "skip.py").write_text("old value\n", encoding="utf-8")
        modules = tmp_path / "node_modules"
        modules.mkdir()
        (modules / "dep.py").write_text("old value\n", encoding="utf-8")
        __import__("subprocess").run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

        result = SearchReplaceTool().execute(
            pattern="old",
            replacement="new",
            path=str(tmp_path),
            file_pattern="*",
            dry_run=False,
        )
        assert result.success
        assert keep.read_text(encoding="utf-8") == "new value\n"
        assert secret.read_text(encoding="utf-8") == "old value\n"
        assert (hidden / "skip.py").read_text(encoding="utf-8") == "old value\n"
        assert (modules / "dep.py").read_text(encoding="utf-8") == "old value\n"

    def test_search_replace_regex_capture_group(self, tmp_path):
        target = tmp_path / "sample.py"
        target.write_text("foo12 bar\n", encoding="utf-8")
        result = SearchReplaceTool().execute(
            pattern=r"foo(\d+)",
            replacement=r"bar\1",
            path=str(target),
            regex=True,
            dry_run=False,
        )
        assert result.success
        assert target.read_text(encoding="utf-8") == "bar12 bar\n"

    def test_search_replace_max_files_caps_writes(self, tmp_path):
        first = tmp_path / "a.py"
        second = tmp_path / "b.py"
        third = tmp_path / "c.py"
        for path in (first, second, third):
            path.write_text("old\n", encoding="utf-8")
        result = SearchReplaceTool().execute(
            pattern="old",
            replacement="new",
            path=str(tmp_path),
            file_pattern="*.py",
            dry_run=False,
            max_files=1,
        )
        assert result.success
        changed = [path for path in (first, second, third) if path.read_text(encoding="utf-8") == "new\n"]
        kept = [path for path in (first, second, third) if path.read_text(encoding="utf-8") == "old\n"]
        assert len(changed) == 1
        assert len(kept) == 2
        assert result.metadata["files_modified"] == 1
        assert result.metadata.get("total_replacements") == 1


class TestNativeHotPathParity:
    def _force_python(self, monkeypatch):
        monkeypatch.setenv("CLIS_NATIVE", "0")
        from clis.native import reset_native_cache

        reset_native_cache()

    def test_read_file_native_matches_python(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.builtin import ReadFileTool

        short = tmp_path / "short.txt"
        short.write_text("alpha\nbeta\n", encoding="utf-8")
        long = tmp_path / "long.txt"
        long.write_text("\n".join(f"line {index}" for index in range(12)), encoding="utf-8")
        huge = tmp_path / "huge.txt"
        huge.write_text(("x" * 80 + "\n") * 500, encoding="utf-8")
        binary = tmp_path / "binary.bin"
        binary.write_bytes(b"\xff\xfe\x00\x01")

        reader = ReadFileTool()
        native_short = reader.execute(path=str(short))
        native_lines = reader.execute(path=str(long), max_lines=3)
        native_huge = reader.execute(path=str(huge))
        native_binary = reader.execute(path=str(binary))

        self._force_python(monkeypatch)
        python_short = reader.execute(path=str(short))
        python_lines = reader.execute(path=str(long), max_lines=3)
        python_huge = reader.execute(path=str(huge))
        python_binary = reader.execute(path=str(binary))
        reset_native_cache()

        assert native_short.output == python_short.output == "alpha\nbeta\n"
        assert native_lines.output == python_lines.output
        assert "truncated, showing first 3 lines" in native_lines.output
        assert native_huge.output == python_huge.output
        assert "truncated, showing first 400 lines" in native_huge.output
        assert not native_binary.success and not python_binary.success
        assert native_binary.error == python_binary.error

    def test_edit_file_trailing_space_aligns_on_both_paths(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache
        from clis.tools.filesystem.edit_file import EditFileTool, _match_span

        original = "hello  \nworld\n"
        from clis.native import match_span as native_match_span

        native_span = native_match_span(original, "hello\nworld")
        matched, status = _match_span(original, "hello\nworld")
        assert native_span is not None
        assert native_span["status"] == "aligned"
        assert native_span["span"] == original
        assert status == "aligned"
        assert matched == original

        native_file = tmp_path / "native.txt"
        native_file.write_text(original, encoding="utf-8")
        native = EditFileTool().execute(
            path=str(native_file),
            old_content="hello\nworld",
            new_content="hi\nworld",
        )
        assert native.success
        assert "Whitespace was aligned" in native.output

        self._force_python(monkeypatch)
        python_matched, python_status = _match_span(original, "hello\nworld")
        python_file = tmp_path / "python.txt"
        python_file.write_text(original, encoding="utf-8")
        python = EditFileTool().execute(
            path=str(python_file),
            old_content="hello\nworld",
            new_content="hi\nworld",
        )
        reset_native_cache()
        assert python_status == "aligned"
        assert python_matched == matched
        assert python.success
        assert "Whitespace was aligned" in python.output
        assert native_file.read_text(encoding="utf-8") == python_file.read_text(encoding="utf-8")

    def test_search_replace_native_matches_python(self, tmp_path, monkeypatch):
        from clis.native import reset_native_cache

        native_dir = tmp_path / "native"
        python_dir = tmp_path / "python"
        native_dir.mkdir()
        python_dir.mkdir()
        for root in (native_dir, python_dir):
            (root / "sample.py").write_text("foo12\n", encoding="utf-8")

        native = SearchReplaceTool().execute(
            pattern=r"foo(\d+)",
            replacement=r"bar\1",
            path=str(native_dir / "sample.py"),
            regex=True,
            dry_run=False,
        )
        self._force_python(monkeypatch)
        python = SearchReplaceTool().execute(
            pattern=r"foo(\d+)",
            replacement=r"bar\1",
            path=str(python_dir / "sample.py"),
            regex=True,
            dry_run=False,
        )
        reset_native_cache()
        assert native.success and python.success
        assert (native_dir / "sample.py").read_text(encoding="utf-8") == "bar12\n"
        assert (python_dir / "sample.py").read_text(encoding="utf-8") == "bar12\n"
        assert native.metadata["total_replacements"] == python.metadata["total_replacements"]


class TestFindDefinitionWalk:
    def test_find_definition_skips_ignored_and_hidden(self, tmp_path):
        from clis.tools.filesystem.find_definition import FindDefinitionTool

        (tmp_path / ".git").mkdir()
        (tmp_path / ".gitignore").write_text("ignored.py\n", encoding="utf-8")
        (tmp_path / "keep.py").write_text("def target_symbol():\n    return 1\n", encoding="utf-8")
        (tmp_path / "ignored.py").write_text("def target_symbol():\n    return 2\n", encoding="utf-8")
        hidden = tmp_path / ".hidden"
        hidden.mkdir()
        (hidden / "skip.py").write_text("def target_symbol():\n    return 3\n", encoding="utf-8")
        modules = tmp_path / "node_modules"
        modules.mkdir()
        (modules / "dep.py").write_text("def target_symbol():\n    return 4\n", encoding="utf-8")
        __import__("subprocess").run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

        result = FindDefinitionTool().execute(symbol="target_symbol", path=str(tmp_path))
        assert result.success
        files = [item["file"] for item in result.metadata["results"]]
        assert any(path.endswith("keep.py") for path in files)
        assert not any("ignored.py" in path for path in files)
        assert not any("skip.py" in path for path in files)
        assert not any("dep.py" in path for path in files)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
