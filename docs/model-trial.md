# E08 Windows CPU feasibility

Use native x64 Windows and Python 3.12. Place these exact files in the project's ignored `.cache/model-trial` directory. The trial checks the download size and SHA-256 before extracting the runtime or loading the weights.

| Artifact | Pin and license | SHA-256 |
| --- | --- | --- |
| `Qwen3-1.7B-Q8_0.gguf` | Qwen3-1.7B, Q8_0, revision `90862c4b9d2787eaed51d12237eafdfe7c5f6077`, Apache-2.0. [Pinned model and download](https://huggingface.co/Qwen/Qwen3-1.7B-GGUF/blob/90862c4b9d2787eaed51d12237eafdfe7c5f6077/Qwen3-1.7B-Q8_0.gguf) | `061b54daade076b5d3362dac252678d17da8c68f07560be70818cace6590cb1a` |
| `llama-b6500-bin-win-cpu-x64.zip` | llama.cpp b6500, commit `a7a98e0fffed794396b3fbad4dcdbbc184963645`, MIT. Keep the notices in the archive with its binaries. [Pinned release](https://github.com/ggml-org/llama.cpp/releases/tag/b6500) · [License](https://github.com/ggml-org/llama.cpp/blob/a7a98e0fffed794396b3fbad4dcdbbc184963645/LICENSE) | `73e00267e852e666a6fce2c3fb7a2603dd1934a37259f3f45c2c1b6983fa605a` |

~~~powershell
python -m scripts.project model-trial
~~~

The trial runs one CPU server on `127.0.0.1:8080` with four inference threads, one slot, a 2,048-token context and a 16-token completion cap. It uses the embedded GGUF tokenizer and Jinja chat template with thinking disabled. Ten fixed synthetic prompts cover eight direct or version-scoped lookups and two missing-answer cases. The first request uses a newly loaded process with startup warmup disabled. Later requests reuse that process with prompt caching disabled. The Windows file cache is uncontrolled. Use `--no-mmap` to repeat the direct tensor load under the same resource ceilings.

The startup limit is 60 seconds, the request limit is 25 seconds, and the server process limit is 240 seconds. The watchdog checks Windows memory counters every 200 ms. It stops the server if its peak working set exceeds 2.5 GiB or if four consecutive samples show less than 256 MiB of available system RAM. The JSON report records actual peak process working set and the minimum sampled available physical RAM as separate measurements. A successful run records wall, prefill and decode latency for each prompt alongside token counts and an exact-match check. The command exits nonzero on a blocker and retains any measurements collected before it stopped.

The probe writes a report and private server log beneath an isolated run directory in `.cache/model-trial`. Only sanitized reports belong in [the evidence directory](../evidence/model-trial). These probes measure feasibility on one machine. Human-reviewed support scoring, tool authorization and one-time holdout evaluation remain separate product gates. The trial does not use the database or activate an application model.

## Observed runs

The Windows host reported an Intel Core i5-11300H with eight logical CPUs and 7.75 GiB of usable physical RAM. Both artifact hashes matched and the executable reported build 6500 at `a7a98e0f`. The memory-mapped run reached readiness and verified the 2,048-token context and embedded template. The direct-load run reached the physical-memory floor during startup.

| Run | Startup | Peak process working set | Lowest available system RAM | Result |
| --- | ---: | ---: | ---: | --- |
| [Memory mapped, first attempt](../evidence/model-trial/20261202T070021Z-b2ffef04.json) | 17.141 s | 1,303 MiB | 345 MiB | The first completion timed out at the 25-second deadline. |
| [Direct load](../evidence/model-trial/20261202T070248Z-22b44bf7.json) | Blocked during startup | 554 MiB | 188 MiB | The watchdog stopped the server after 20.016 s. |
| [Memory mapped, after downloads completed](../evidence/model-trial/20261202T070439Z-cab19756.json) | 16.750 s | 1,698 MiB | 406 MiB | The first completion timed out after 25.015 s. |

These December 2 attempts left E08 blocked under the stated limits. No probe returned a completed answer, so warm latency, decode rate and answer support are unmeasured. The model remains a candidate pending a bounded trial on existing hardware with more available RAM.

## December 21 comparison

The original pinned Qwen3-1.7B Q8_0 and llama.cpp build 6500 completed all ten synthetic probes under the existing memory, time and request limits. The [recorded run](../evidence/model-trial/20261221T071018Z-8a0186e5.json) matched all ten expected answers, including both missing-answer cases. Startup took 0.734 s, the first request took 4.813 s and warm requests ranged from 0.765 to 1.031 s. Peak process working set was about 2,022 MiB and minimum available system RAM was about 480 MiB. Host load and Windows file-cache state were uncontrolled. The [coordinator rerun](../evidence/model-trial/20261221T071842Z-8ba5711a.json) completed all ten probes and matched 10 expected answers.

The [smaller candidate](../evidence/model-trial/20261221T070432Z-ead32cfd.json) reached about 871 MiB peak working set with a 0.500 s first request. It matched 3 of 10 answers, including both abstentions and only one of eight answerable questions. The original remains the engineering candidate. [Pinned Qwen artifact](https://huggingface.co/Qwen/Qwen3-0.6B-GGUF/blob/8e42d41f70cb6c571f58c3f31bd9287b372d97cc/Qwen3-0.6B-Q4_K_M.gguf)

These fixed synthetic probes establish hardware feasibility. Product integration and answer-quality evaluation remain open. No reviewed or held-out cases were used.
