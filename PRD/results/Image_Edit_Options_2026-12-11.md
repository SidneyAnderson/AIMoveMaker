# Image edit and identity options, December 11, 2026

Sid asked whether Krea 2 is still the best choice for identity edits, after a video review of a new open image
model ("New FREE local 'Nanobanana' is here. 4K + precise editing", AI Search, December 10, 2026, from about 15:35,
the multi-reference section). Nothing here was run on our hardware. The comparisons are the video's, and the
repository facts were read from Hugging Face and GitHub on December 11.

## The model in the video: Ideogram 4.6 dev

| Item | Finding |
|---|---|
| Repos | `ideogram-ai/Ideogram-4.6-dev` (Diffusers layout), plus `-fp8`, `-nf4` and `-Comfy` repacks; gated "auto" |
| License | `ideogram-4-6-non-commercial` |
| Size | Transformer about 19 GB bf16 (9.6 GB int8); Qwen3-VL-8B text encoder; FLUX.2 VAE |
| Sampling | 12 steps; outputs up to 4K |
| Diffusers | Pipeline PR #15555 merged December 9, 2026; in no release yet (latest is 0.43.0, the version we pin) |
| Strength | Local edits that leave everything else unchanged at the pixel level ("Snapback"), multi-reference composition, text rendering |
| Identity | In the video's multi-reference test it did not keep the face from the first photo (Qwen Image 2.1 also failed); MiniMax's model kept it |
| Against Krea 2 | The video rated Krea 2 better for realism, skin and anatomy; Ideogram better for text |

## Where that leaves our routes

- **Identity edits (v1.6 C5-02, Route A, Krea 2).** Ideogram 4.6 is not a better identity tool. It lost the
  identity in the video's own test, and its license is non-commercial. Krea 2 stays the plan for Route A, but Route A
  remains blocked: it needs Diffusers PR #14370, still open (last updated August 3, 2026), or that code vendored. The
  identity LoRA `conradlocke/krea2-identity-edit` has v1.2 files; V2 stays excluded.
- **Item edits (Klein's role, C14).** Ideogram's pixel-preserving edits suit this role. It would need the next
  Diffusers release (or a pin to a commit), a license decision by Sid, and a Phase 0 run. No change proposed now.
- **MiniMax-H3-Image.** It kept the identity in the video's multi-reference test. The video also notes it adds
  detail to faces when restoring, so it is less faithful as a restorer. Its local runtime is now built (PR #54) with
  reference images as `<Picture 1>`, `<Picture 2>`; once converted and measured it is a candidate identity route
  that needs no unmerged Diffusers code. Its quality for our characters is for Sid to judge from renders.

## Recommendation

Keep Krea 2 as the Route A target and do not adopt Ideogram 4.6. Measure H3-Image after its conversion, then render
a few character edits with it so Sid can compare it with the FLUX face pass.
