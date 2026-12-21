"""Check that shipped guides refer to publishable project files."""

from html.parser import HTMLParser
from pathlib import Path
import posixpath
import re
import subprocess
import unicodedata
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt

ROOT = Path(__file__).resolve().parents[2]
# Required even when a deletion would remove the guide from discovery.
DOCUMENTS = (
    "README.md",
    "DESIGN.md",
    "docs/design/research.md",
    "docs/design/decisions.md",
    "docs/design/reviews.md",
    "docs/design/redesign-delivery.md",
    "docs/research/experiment-analysis.md",
    "docs/research/experiment-analysis-validation.md",
    "docs/research/independent-review.md",
    "docs/data/experiment-analytics-contract.md",
    "docs/data/market-observations.md",
    "docs/personal-data-workspace.md",
    "docs/liquidity.md",
    "docs/monitor-live.md",
    "docs/current-pregame.md",
    "docs/ev-checkpoint-experiment.md",
    "docs/paper-experiments.md",
    "docs/bet-journal.md",
    "docs/storage-ownership.md",
    "docs/odds-archive-operations.md",
    "docs/CI.md",
    "docs/hetzner.md",
    "docs/postgresql-roles.md",
    "docs/architecture.md",
    "docs/benchmark-ev.md",
    "docs/sportsgameodds-operations.md",
    "docs/fee-coverage-policy.md",
    "docs/novig-nflwin-modeled-basis.md",
    "docs/combined-occurrence-input-contract.md",
    "docs/comparison-board-api-contract.md",
    "docs/comparison-slate-api-contract.md",
    "docs/configuration.md",
    "docs/acquisition.md",
    "docs/raw-prices.md",
    "docs/development.md",
    "docs/current-row-storage.md",
    "docs/data-app-runtime-contract.md",
    "docs/latest-board-results.md",
    "docs/broad-coverage.md",
    "docs/error-handling.md",
    "docs/estimated-runtime.md",
    "docs/market-data-gaps.md",
    "docs/native-retained-coverage.md",
    "docs/native-trading.md",
    "docs/native-review-records.md",
    "docs/offline-opportunities.md",
    "docs/offline-pricing.md",
    "docs/reference-contracts.md",
    "docs/requested-trade-financial-contract.md",
    "docs/security.md",
    "docs/scanner-projection-contract.md",
    "docs/scanner-ticket-contract.md",
    "docs/scanner-client-contract.md",
    "docs/scanner-transition-contract.md",
    "docs/scanner-summary-contract.md",
    "docs/scanner-preparation-contract.md",
    "docs/scanner-readiness-contract.md",
    "docs/examples/scanner-readiness-1/README.md",
    "docs/examples/current-pregame-1/README.md",
    "docs/scanner-usage.md",
    "docs/examples/opportunity-summaries-1/README.md",
    "docs/examples/scanner-transitions-1/README.md",
    "docs/examples/selected-ticket-1/README.md",
    "docs/scanner-qualification-decisions.md",
    "docs/examples/scanner-1/README.md",
    "docs/sports-integration.md",
    "docs/ui-design.md",
    "docs/local-ui-development.md",
    "docs/contracts/predict-admin-1.md",
    "docs/contracts/predict-current-1.md",
    "docs/contracts/predict-retained-prices-1.md",
    "offline/odds_api/README.md",
    "offline/scanner/README.md",
)


# Frozen evidence and policy inputs. A new file in either directory is still checked.
FIXTURES = {
    "app/fixtures/native-scoring-scope/kalshi-college-basketball-winner-20261211.md",
    "app/fixtures/native-scoring-scope/polymarket-us-sports-20261028.md",
    "app/fixtures/novig-fees-review-20261104.md",
    "app/fixtures/novig-fees-review-20261105.md",
    "app/fixtures/polymarket-us-fees-20261028.md",
    "app/fixtures/polymarket-us-fees-review-20261028.md",
    "app/fixtures/polymarket-us-fees-review-20261103.md",
    "app/fixtures/polymarket-us-fees-review-20261104.md",
    "app/fixtures/polymarket-us-fees-review-20261105.md",
    "app/fixtures/prophetx-fees-review-20261104.md",
    "app/fixtures/prophetx-fees-review-20261105.md",
    "tests/fixtures/comparison-oracles/estimate-policy.md",
    "tests/fixtures/comparison-oracles/probability-policy.md",
}
HISTORIES = {
    "docs/engineering/novig-paper-execution-20261218.md",
    "docs/engineering/pregame-occurrence-matching-20261218.md",
    "docs/engineering/source-to-dashboard-handoff-20261220.md",
    "docs/engineering/phase2-20261122/queue.md",
}
EVIDENCE_NOTICE = (
    "Paths under `.local/` and `test-results/` refer to evidence retained in the\n"
    "original checkout."
)


class References(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self.anchors = set()
        self.headings = set()
        self.evidence_notice = False

    def handle_starttag(self, tag, attrs):
        for key, value in attrs:
            if value and (key == "id" or (key == "name" and tag == "a")):
                self.anchors.add(value)
            if value and key in {"href", "src"}:
                self.links.append(value)

    def heading(self, children):
        title = "".join(
            t.content for t in children if t.type in {"text", "code_inline", "image"}
        )
        slug = "".join(
            char
            for char in title.lower().replace(" ", "-")
            if char in "-_" or unicodedata.category(char)[0] in "LMN"
        )
        key, duplicate = slug, 0
        while key in self.headings:
            duplicate += 1
            key = f"{slug}-{duplicate}"
        self.headings.add(key)
        self.anchors.add(key)


def parse(parser, source):
    refs = References()
    tokens = parser.parse(source)
    introduction = True
    for i, block in enumerate(tokens):
        if block.type == "heading_open" and block.tag != "h1":
            introduction = False
        if block.type == "html_block":
            refs.feed(block.content)
        if block.type != "inline":
            continue
        if (
            introduction
            and block.level == 1
            and tokens[i - 1].type == "paragraph_open"
            and block.content.startswith(EVIDENCE_NOTICE)
        ):
            refs.evidence_notice = True
        if i and tokens[i - 1].type == "heading_open":
            refs.heading(block.children)
        for token in block.children:
            if token.type == "html_inline":
                refs.feed(token.content)
            elif token.type == "link_open":
                refs.links.append(token.attrGet("href"))
            elif token.type == "image":
                refs.links.append(token.attrGet("src"))
    return refs


def historical_evidence(name, refs, filename):
    if name not in HISTORIES or not refs.evidence_notice:
        return False
    prefix = "../" * len(Path(name).parent.parts)
    path = filename.removeprefix(prefix)
    return (
        path != filename
        and path.startswith((".local/", "test-results/"))
        and path.rstrip("/") == posixpath.normpath(path)
        and ".." not in path.split("/")
    )


def validate(root):
    root = root.resolve()
    tracked = set(
        subprocess.check_output(
            ["git", "ls-files", "--cached", "-z"], cwd=root, text=True
        ).split("\0")
    ) - {""}
    directories = {p.as_posix() for name in tracked for p in Path(name).parents}
    documents = {name for name in tracked if name.lower().endswith(".md")} - FIXTURES
    missing = set(DOCUMENTS) - documents
    if missing:
        raise ValueError("Missing maintained document: " + ", ".join(sorted(missing)))
    parser = MarkdownIt("commonmark").enable("table")
    # Inspect even file: destinations that the renderer would otherwise suppress.
    parser.validateLink = lambda url: True
    parsed = {}
    optional = required = 0
    for name in sorted(documents):
        document = root / name
        if not document.is_file() or document.resolve() != document:
            raise ValueError("Missing maintained document: " + name)
        source = document.read_text()
        if re.search(r"/(?:Users|home)/[^/\s]+/", source):
            raise ValueError("Personal filesystem path in maintained document: " + name)
        if name not in parsed:
            parsed[name] = parse(parser, source)
        for target in parsed[name].links:
            url = urlsplit(target)
            if url.scheme in {"https", "http", "mailto"}:
                continue
            filename = unquote(url.path)
            label = f"{name}: {target}"
            if url.scheme or url.netloc or filename.startswith("/") or "\\" in filename:
                raise ValueError(f"Missing/escaping maintained link: {label}")
            if historical_evidence(name, parsed[name], filename):
                optional += 1
                continue
            relative = (
                posixpath.normpath(posixpath.join(posixpath.dirname(name), filename))
                if filename
                else name
            )
            path = root / relative
            if (
                relative == ".."
                or relative.startswith("../")
                or not path.exists()
                or path.resolve() != path
            ):
                raise ValueError(f"Missing/escaping maintained link: {label}")
            if (
                (relative not in tracked and relative not in directories)
                or relative.split("/")[0]
                in {".local", ".venv", "evidence", "test-results", "node_modules"}
                or path.name == "PLAN.md"
                or (
                    path.name.startswith(".env")
                    and path.name
                    not in {".env.example", ".env.sample", ".env.template"}
                )
            ):
                raise ValueError(f"Local-only reference in maintained link: {label}")
            required += 1
            if not url.fragment:
                continue
            fragment = unquote(url.fragment)
            if relative.lower().endswith(".md"):
                if relative not in parsed:
                    parsed[relative] = parse(parser, path.read_text())
                if fragment in parsed[relative].anchors:
                    continue
            elif path.is_file() and (
                match := re.fullmatch(r"L(\d+)(?:-L(\d+))?", fragment)
            ):
                start = int(match[1])
                if (
                    1
                    <= start
                    <= int(match[2] or start)
                    <= len(path.read_bytes().splitlines())
                ):
                    continue
            raise ValueError(f"Missing maintained anchor: {label}")
    print(
        f"PASS: {len(documents)} tracked documents, {required} required references, "
        f"{optional} private historical references, {len(tracked & FIXTURES)} frozen inputs"
    )


if __name__ == "__main__":
    validate(ROOT)
