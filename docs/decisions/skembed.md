# skembed: text embeddings on CPU

| | |
|---|---|
| **Status** | `built` |
| **Pick** | Hugging Face Text Embeddings Inference `cpu-1.9.4` (Apache-2.0) |
| **Runner-up** | Ollama embeddings |
| **Role** | [`v1/ansible/optional/skembed`](../../v1/ansible/optional/skembed/README.md) |
| **Last reviewed** | 2026-12-03 |

## What this slot is for

One embedding model served on CPU behind an OpenAI-compatible
`POST /v1/embeddings`, internal only. [skai](./skai.md) embeds uploads and
fetched web pages with it; [skcorpus](./skcorpus.md) embeds queries against
collections that were built with the same model. The point is that no GPU is
needed for query-time embeddings and that the model which built a
collection is exactly the one that queries it. It replaces calling a hosted
embeddings API with private text.

Note: this is not an in-house server. The role runs the upstream TEI image
unchanged; only the deploy and checks are ours.

## What we required

- **OpenAI-compatible endpoint**, so every consumer uses the same client.
- **CPU performance** good enough for chat latency (tens to a few hundred ms
  per query).
- **Local model directory** so nodes can stay offline, and a pinned model.
- **Image pinnable by digest**, versioned CPU tags.
- **License**: OSI open source.

## Contenders

| Project | License | Footprint | SSO | Strengths | Weaknesses | Verdict |
|---|---|---|---|---|---|---|
| Text Embeddings Inference (TEI) | Apache-2.0 | 1 container; a BGE-M3 sized model uses about 2.5 GB | API key | Rust server with token-based batching, `/v1/embeddings`, versioned CPU and GPU images, BERT, XLM-RoBERTa, Nomic, Jina, Qwen and Mistral families | One model per instance; a model outside the supported architectures does not load | **Pick** |
| Ollama | MIT | 1 container | none (API key via proxy) | `/api/embed` and OpenAI `/v1/embeddings`, easy model pulls, also serves chat models | GGUF models only, so the vectors may differ from a collection built with the original weights; weaker batching for bulk work | Runner-up |
| Infinity | MIT for the Python v1 line; v3 under the custom "Infinity Restricted MIT License" | 1 container | API key | Many model types including rerankers and CLIP | v1 is in maintenance; v3 is source-available, not OSI, and needs an Ampere-class GPU | Rejected: license and GPU need for v3 |
| In-house sentence-transformers service | ours | 1 container, PyTorch | ours | Any model the library loads | We would maintain a server, batching and an API that TEI already provides | Rejected: no reason to build |

## Why the pick

1. **Same weights as the collections.** TEI loads the original Hugging Face
   model from a mounted directory, so query vectors match the corpus
   vectors; skcorpus checks this coherence continuously.
2. **CPU performance.** Rust, ONNX or candle with MKL, and token-based
   batching.
3. **Operational fit.** Versioned, digest-pinnable CPU images and an
   OpenAI-shaped API.
4. **License.** Apache-2.0.

Weaknesses we accept: one model per service (a second model is a second
deploy of the role), and a model architecture TEI does not support needs a
different server.

## When we would switch

To **Ollama** if an estate already runs it for chat models on the same
hardware and its collections are built with the Ollama variant of the model.
Revisit if TEI's CPU images stop being published or its license changes.

Our pin is `cpu-1.9.4`; upstream released `v1.10.1` on 2026-12-02.

## Sources

- TEI repo, license and releases: https://github.com/huggingface/text-embeddings-inference and https://github.com/huggingface/text-embeddings-inference/releases
- Ollama embed API and OpenAI compatibility: https://docs.ollama.com/api/embed and https://docs.ollama.com/api/openai-compatibility
- Infinity (v1 MIT, v3 restricted license, GPU requirement): https://github.com/michaelfeil/infinity
