# Context Budget for Long-Running Remote Sessions

Screenshots accumulate monotonically in conversation history and rapidly inflate latency and token cost.

1. **Keep total inline images in single digits per task**: Rely on default `ocr=true, include_image=false` (`result_mode="ocr"`) for known windows, navigation, and form verification.
2. **Crop tightly when images are permitted**: When `vision_policy` allows cropped images and layout inspection is genuinely required, pass `region=[left, top, right, bottom]` and `max_width=960`.
3. **Use `kvm_shot` for audit trails**: `kvm_shot` stores evidence to disk (`0600`) and returns only metadata, SHA-256 digest, and OCR words—zero image bytes enter the conversation transcript.
4. **Delegate waiting to `kvm_wait`**: Never loop `kvm_observe` in model turns waiting for progress bars or page loads; let `kvm_wait` poll locally on `127.0.0.1` and return once.
