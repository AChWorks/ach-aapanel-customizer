"""Conservative content-only classification; never execute changed product code."""
import html
from html.parser import HTMLParser
import io
import json
import re
import subprocess
import tokenize


def python_tokens(source):
    # Keep strings, executable tokens, indentation and special comment
    # directives. Plain comments/blank lines are not runtime behavior.
    result = []
    for item in tokenize.tokenize(io.BytesIO(source).readline):
        if item.type == tokenize.NL:
            continue
        if item.type == tokenize.COMMENT and not re.match(
                r"#\s*(?:!|.*coding\s*[:=]|type:|noqa\b|fmt:|pragma:|pylint:|ruff:|pyright:|mypy:)",
                item.string):
            continue
        result.append((item.type, item.string))
    return result


def python_comment_only(before, after):
    try:
        if python_tokens(before) != python_tokens(after):
            return False
        compile(after, "<changed source>", "exec")
        return True
    except (SyntaxError, UnicodeError, tokenize.TokenError, ValueError):
        return False


class PresentationLabels(HTMLParser):
    """Find plain static labels; retain all markup, attributes and script data."""

    def __init__(self, source):
        super().__init__(convert_charrefs=False)
        self.source = source
        self.lines = [0, *(match.end() for match in re.finditer(r"\n", source))]
        self.spans = []
        self.start = None
        self.tag = None
        self.blocked = []
        self.feed(source)
        self.close()

    def source_offset(self):
        row, column = self.getpos()
        return self.lines[row - 1] + column

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "textarea", "template", "iframe", "svg", "math", "noscript", "xmp"}:
            self.blocked.append(tag)
        # Nested markup inside a button is not a plain label.
        if self.start is not None:
            self.start = None
        plain_button = tag == "button" and [
            value for name, value in attrs if name == "type"] == ["button"]
        plain_heading = tag in {"h1", "h2", "h3", "h4", "h5", "h6"} and not attrs
        if not self.blocked and (plain_button or plain_heading):
            self.start = self.source_offset() + len(self.get_starttag_text())
            self.tag = tag

    def handle_startendtag(self, tag, attrs):
        self.start = None

    def handle_endtag(self, tag):
        if tag == self.tag and self.start is not None:
            end = self.source_offset()
            text = self.source[self.start:end]
            # Preserve markup and refuse an
            # empty accessible label. Entities remain ordinary text.
            if "<" not in text and ">" not in text and html.unescape(text).strip():
                self.spans.append((self.start, end))
        self.start = None
        if self.blocked and self.blocked[-1] == tag:
            self.blocked.pop()


def presentation_projection(source):
    text = source.decode("utf-8")
    parser = PresentationLabels(text)
    pieces = []
    cursor = 0
    for start, end in parser.spans:
        pieces.extend((text[cursor:start], "\0LABEL\0"))
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces)


def presentation_copy_only(before, after):
    try:
        return presentation_projection(before) == presentation_projection(after)
    except (UnicodeError, ValueError, AssertionError, IndexError):
        return False

def php_comment_only(before, after):
    """Use PHP's tokenizer, preserving docblocks and metadata-bearing tokens."""
    # Line-sensitive constants may change when ordinary comments move.
    if any(marker in source for source in (before, after)
           for marker in (b"__LINE__", b"__COMPILER_HALT_OFFSET__", b"__halt_compiler")):
        return False
    # Only fixed tokenizer code executes, never the supplied PHP source.
    program = r"""
    function signature($source) {
        $result = [];
        foreach (token_get_all($source, TOKEN_PARSE) as $token) {
            if (is_array($token)) {
                if ($token[0] === T_WHITESPACE) continue;
                if ($token[0] === T_COMMENT &&
                    !preg_match('/(?:@|phpcs|phpstan|psalm|noinspection|Plugin Name:|Version:)/i', $token[1])) continue;
                $result[] = [$token[0], $token[1]];
            } else {
                $result[] = $token;
            }
        }
        return $result;
    }
    $sources = json_decode(stream_get_contents(STDIN), true, 512, JSON_THROW_ON_ERROR);
    echo signature($sources[0]) === signature($sources[1]) ? 'same' : 'different';
    """
    try:
        result = subprocess.run(["php", "-r", program],
                                input=json.dumps([before.decode("utf-8"), after.decode("utf-8")]),
                                text=True, capture_output=True, timeout=10)
        return result.returncode == 0 and result.stdout == "same"
    except (OSError, UnicodeError, subprocess.SubprocessError):
        return False
