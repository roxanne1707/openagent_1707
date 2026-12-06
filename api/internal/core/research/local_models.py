"""Optional CPU inference for fixed, local ONNX MiniLM encoders."""
from pathlib import Path
import numpy as np

class LocalEncoder:
    def __init__(self, path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        directory = Path(path)
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=256)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(directory / "model_quint8_avx2.onnx"),
                                           sess_options=options, providers=["CPUExecutionProvider"])

    def run(self, texts):
        batch = self.tokenizer.encode_batch(texts)
        mask = np.asarray([x.attention_mask for x in batch], dtype=np.int64)
        inputs = {"input_ids": np.asarray([x.ids for x in batch], dtype=np.int64),
                  "token_type_ids": np.asarray([x.type_ids for x in batch], dtype=np.int64),
                  "attention_mask": mask}
        output = self.session.run(None, {x.name: inputs[x.name] for x in self.session.get_inputs()})[0]
        return output, mask

    def embed(self, texts):
        output, mask = self.run(texts)
        pooled = (output * mask[:, :, None]).sum(axis=1) / mask.sum(axis=1, keepdims=True)
        return pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-12)

    def predict(self, pairs):
        scores, _ = self.run(pairs)
        if scores.shape != (len(pairs), 1):
            raise ValueError("Expected one relevance logit per query-passage pair")
        return scores[:, 0]

