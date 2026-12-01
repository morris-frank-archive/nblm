# This repo is its own tap: brew tap morris-frank/nblm https://github.com/morris-frank/nblm
# HEAD-only on purpose: no release tarballs to cut, `brew upgrade --fetch-HEAD` pulls main.
class Nblm < Formula
  desc "NotebookLM notebooks from every account in one TUI; sources in, audio overview out"
  homepage "https://github.com/morris-frank/nblm"
  head "https://github.com/morris-frank/nblm.git", branch: "main"
  license "MIT"

  # The script is PEP 723: uv resolves its Python and dependencies on first run.
  depends_on "fzf"
  depends_on "uv"

  def install
    bin.install "nblm.py" => "nblm"
  end

  test do
    assert_match "usage", shell_output("#{bin}/nblm --help")
  end
end
