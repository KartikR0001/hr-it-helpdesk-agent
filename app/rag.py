"""Policy documents in Chroma: one chunk per numbered section, each with a citable label."""

import re
from dataclasses import dataclass
from pathlib import Path

import chromadb
import numpy as np
from huggingface_hub import hf_hub_download
from onnxruntime import InferenceSession
from tokenizers import Tokenizer

COLLECTION = "policies"
EMBEDDING_MODEL = "sentence-transformers/all-MiniLM-L6-v2"
TOP_K = 5
# Cosine distance. Unrelated questions land above this; the LLM judges what is left.
MAX_DISTANCE = 0.8

TITLE = re.compile(r"^# (?P<doc>[A-Z]{2}-\d{2}) (?P<title>.+)$", re.M)
SECTION = re.compile(r"^## (?P<number>\d+)\. (?P<heading>.+)\n(?P<body>(?:(?!^## ).*\n?)*)", re.M)


@dataclass(frozen=True)
class Excerpt:
    label: str  # what the LLM cites, e.g. "HR-01 §3"
    title: str
    file: str
    text: str
    distance: float = 0.0


def load_sections(folder: Path) -> list[Excerpt]:
    sections = []
    for path in sorted(folder.glob("*.md")):
        content = path.read_text()
        title = TITLE.search(content)
        if not title:
            raise ValueError(f"{path.name} must start with a title like '# HR-01 Leave Policy'")
        for section in SECTION.finditer(content):
            sections.append(
                Excerpt(
                    label=f"{title['doc']} §{section['number']}",
                    title=f"{title['title']}: {section['heading']}",
                    file=path.name,
                    text=section["body"].strip(),
                )
            )
    if not sections:
        raise ValueError(f"No policy sections found in {folder}")
    return sections


class Embedder:
    """MiniLM sentence embeddings on ONNX, which avoids installing PyTorch."""

    def __init__(self) -> None:
        self.tokenizer = Tokenizer.from_file(hf_hub_download(EMBEDDING_MODEL, "tokenizer.json"))
        self.tokenizer.enable_truncation(256)
        self.tokenizer.enable_padding()
        self.session = InferenceSession(hf_hub_download(EMBEDDING_MODEL, "onnx/model.onnx"))

    def __call__(self, texts: list[str]) -> np.ndarray:
        encoded = self.tokenizer.encode_batch(texts)
        ids = np.array([e.ids for e in encoded], dtype=np.int64)
        mask = np.array([e.attention_mask for e in encoded], dtype=np.int64)
        inputs = {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)}
        tokens = self.session.run(None, inputs)[0]
        # Average the real tokens, ignoring padding.
        return (tokens * mask[..., None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)


class PolicyIndex:
    def __init__(self, policies_dir: Path, chroma_dir: Path):
        self.embed = Embedder()
        client = chromadb.PersistentClient(
            path=str(chroma_dir), settings=chromadb.Settings(anonymized_telemetry=False)
        )
        self.collection = client.get_or_create_collection(
            COLLECTION, configuration={"hnsw": {"space": "cosine"}}, embedding_function=None
        )
        # Sync on every start, so edited and deleted sections never linger in the index.
        sections = load_sections(policies_dir)
        labels = [s.label for s in sections]
        stale = set(self.collection.get(include=[])["ids"]) - set(labels)
        if stale:
            self.collection.delete(ids=list(stale))
        documents = [f"{s.title}\n{s.text}" for s in sections]
        self.collection.upsert(
            ids=labels,
            documents=documents,
            embeddings=self.embed(documents),
            metadatas=[{"title": s.title, "file": s.file, "text": s.text} for s in sections],
        )

    def search(self, queries: list[str]) -> list[Excerpt]:
        """Best matches across all queries, closest first."""
        result = self.collection.query(
            query_embeddings=self.embed(queries), n_results=TOP_K, include=["metadatas", "distances"]
        )
        best: dict[str, Excerpt] = {}
        for ids, metadatas, distances in zip(result["ids"], result["metadatas"], result["distances"]):
            for label, meta, distance in zip(ids, metadatas, distances):
                if distance <= MAX_DISTANCE and (label not in best or distance < best[label].distance):
                    best[label] = Excerpt(label, meta["title"], meta["file"], meta["text"], distance)
        return sorted(best.values(), key=lambda e: e.distance)[:TOP_K]
