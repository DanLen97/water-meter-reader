"""Reevaluate the local V1 or V2 checkpoint against the fixed recipe sets."""
import argparse
import json

import numpy as np
import torch

from inputs import verify_inputs, verify_v1, verify_file
import train_original_strip as v1
import train_original_rollover_v2 as v2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("version", choices=("v1", "v2"))
    args = parser.parse_args()
    verify_inputs()
    verify_v1(v1.OUT)
    torch.set_num_threads(4)
    torch.manual_seed(918772 if args.version == "v1" else 17382)
    module = v1 if args.version == "v1" else v2
    if args.version == "v2":
        original = json.loads((v2.OUT / "metrics.json").read_text())
        verify_file(v1.OUT / "strip-original.pth", original["v1_checkpoint_sha256"])
        verify_file(v2.OUT / "strip-original.onnx", original["onnx_sha256"])
        verify_file(v2.OUT / "strip-original.pth", original["checkpoint_sha256"])
    b, g = v1.wheel_data(), v1.collect()
    pool = {s: [(x[0], x[1]) for x in b[s] + g[s]] for s in ("train", "val", "test")}
    evaluations = {
        "validation": v1.arrays(500,500,"cal",882002,pool["val"]),
        "heldout": v1.arrays(700,700,"test",882003,pool["test"]),
        "unseen_GWF": v1.arrays(0,500,"test",882004,[(x[0],x[1]) for x in g["gwf"]]),
    }
    device = torch.device("cpu")
    net = v1.StripReader().to(device)
    net.load_state_dict(torch.load(module.OUT / "strip-original.pth", weights_only=True, map_location=device))
    results = {name: module.evaluate(net, data, device) for name, data in evaluations.items()}
    net.eval()
    import onnxruntime as ort
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 2
    sess = ort.InferenceSession(str(module.OUT / "strip-original.onnx"), sess_options=opts, providers=["CPUExecutionProvider"])
    x = evaluations["validation"][0][:1].numpy().astype(np.float32)/255
    with torch.inference_mode():
        ref = net(torch.from_numpy(x))
    output = sess.run(None, {"window": x})
    if not all(np.allclose(a, b.numpy(), rtol=1e-4, atol=1e-4) for a,b in zip(output,ref)):
        raise ValueError("ONNX and source checkpoint outputs disagree")
    print(json.dumps(results, indent=2))
    print("ONNX parity verified.")


if __name__ == "__main__":
    main()
