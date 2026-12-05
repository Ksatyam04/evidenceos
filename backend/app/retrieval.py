"""Pinned local embeddings and deterministic ranking over authorized candidates."""

from collections import Counter
from hashlib import file_digest
from math import fsum, log1p
import re
from threading import RLock
import unicodedata

from scripts.project import ROOT


REVISION = "1110a243fdf4706b3f48f1d95db1a4f5529b4d41"
MODEL_SHA = "6fd5d72fe4589f189f8ebc006442dbb529bb7ce38f8082112682524616046452"
TOKENIZER_SHA = "be50c3628f2bf5bb5e3a7f17b1f74611b2561a3a27eeab05e5aa30f411572037"
RUNTIME = "onnxruntime-1.23.2-cpu/tokenizers-0.22.1/numpy-2.2.6"
MODEL_DIR = ROOT / ".cache" / "retrieval" / "minilm"
FORMAT = "evidenceos-hybrid-v1"
DIMENSION = 384
K1, B, RRF_K, DEPTH = 1.2, 0.75, 60, 50
CONFIG = {
    "format": FORMAT, "lexical_tokenizer": f"nfkc-casefold-word-v1/ucd-{unicodedata.unidata_version}",
    "bm25_k1": K1, "bm25_b": B, "rrf_k": RRF_K, "rrf_depth": DEPTH,
    "dense": "masked-mean-l2-float32-cosine-v1", "max_wordpieces": 256,
    "batch_size": 8, "threads": 2, "dimension": DIMENSION,
}
WORDS = re.compile(r"[^\W_]+")


class ModelUnavailable(Exception):
    """The pinned local embedding environment could not run."""


def terms(value):
    return Counter(WORDS.findall(unicodedata.normalize("NFKC", value).casefold()))


class MiniLM:
    """Read only pinned files. Reuse weights and tokenizer, never inputs or results."""

    def __init__(self, directory=MODEL_DIR):
        self.directory = directory
        self.lock = RLock()
        self.session = None

    def _load(self):
        import numpy as np
        import onnxruntime as ort
        import tokenizers

        if (ort.__version__, tokenizers.__version__, np.__version__) != ("1.23.2", "0.22.1", "2.2.6"):
            raise ModelUnavailable
        model = self.directory / "model.onnx"
        tokenizer = self.directory / "tokenizer.json"
        for path, expected in ((model, MODEL_SHA), (tokenizer, TOKENIZER_SHA)):
            with path.open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != expected:
                    raise ModelUnavailable
        self.tokenizer = tokenizers.Tokenizer.from_file(str(tokenizer))
        self.tokenizer.enable_truncation(max_length=CONFIG["max_wordpieces"])
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = CONFIG["threads"]
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
        self.inputs = [item.name for item in self.session.get_inputs()]
        self.np = np

    def encode(self, texts):
        with self.lock:
            try:
                if self.session is None:
                    self._load()
                return self._encode(texts)
            except Exception as exc:
                # Native runtime errors can contain local paths. Expose a stable code.
                raise ModelUnavailable from exc

    def _encode(self, texts):
        np = self.np
        result = []
        size = CONFIG["batch_size"]
        for start in range(0, len(texts), size):
            encodings = self.tokenizer.encode_batch(texts[start:start + size])
            arrays = {
                "input_ids": [encoding.ids for encoding in encodings],
                "attention_mask": [encoding.attention_mask for encoding in encodings],
                "token_type_ids": [encoding.type_ids for encoding in encodings],
            }
            inputs = {name: np.asarray(arrays[name], dtype=np.int64) for name in self.inputs}
            mask = inputs["attention_mask"][..., None]
            hidden, = self.session.run(["last_hidden_state"], inputs)
            pooled = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
            normalized = pooled / np.linalg.norm(pooled, axis=1, keepdims=True)
            if normalized.shape != (len(encodings), DIMENSION) or not np.isfinite(normalized).all():
                raise ModelUnavailable
            result.extend(normalized.astype("<f4"))
        return result


def bm25(rows, query):
    lengths = [sum(row["terms"].values()) for row in rows]
    average = sum(lengths) / len(rows) if rows else 0
    if not average:
        return {}
    weights = {}
    for term in query:
        frequency = sum(term in row["terms"] for row in rows)
        weights[term] = log1p((len(rows) - frequency + 0.5) / (frequency + 0.5))
    scores = {}
    for row, length in zip(rows, lengths, strict=True):
        norm = K1 * (1 - B + B * length / average)
        score = fsum(weights[term] * count * (K1 + 1) / (count + norm)
                     for term in query if (count := row["terms"].get(term, 0)))
        if score > 0:
            scores[row["chunk_id"]] = score
    return scores


def ordered(scores):
    return sorted(scores, key=lambda key: (-scores[key], key))


def rank(rows, question, method, limit, dense_scores=None):
    scores = bm25(rows, terms(question)) if method != "dense" else dense_scores
    if method == "rrf":
        fused = Counter()
        for baseline in (scores, dense_scores):
            for position, chunk_id in enumerate(ordered(baseline)[:DEPTH], 1):
                fused[chunk_id] += 1 / (RRF_K + position)
        scores = fused
    return [(chunk_id, scores[chunk_id]) for chunk_id in ordered(scores)[:limit]]
