#看图读字
"""Load EasyOCR once and serialize CPU inference within this process."""
import os
from functools import lru_cache
from pathlib import Path
from threading import Lock

# 全局互斥锁。EasyOCR 底层是 PyTorch，CPU 推理在多线程并发调用时并不安全
# （可能互相踩内存、返回乱码或崩溃）。FastAPI 会把同步接口丢到线程池里并发执行，
# 所以这里用一把锁把所有 OCR 调用串行化：同一时刻只允许一个请求读图。
# 代价是吞吐受限，但票据识别本来就不是高频操作，稳定性优先。
_lock = Lock()


@lru_cache(maxsize=1)
# @lru_cache(maxsize=1)：懒加载单例。函数没有参数，所以整个进程只会真正执行一次，
# 之后直接返回缓存的 Reader 对象。模型加载要几秒钟、占几百 MB 内存，
# 绝不能每个请求都重新加载。
def reader():
    import easyocr  # 延迟导入：easyocr/torch 导入很重，放到真正用的时候再加载，
    # 这样 FastAPI 启动快，测试时也方便替换（见 test_api.py 里 patch 的写法）

    # 模型权重目录。默认放在本文件旁边的 models/ 下（已被 .gitignore 忽略），
    # 也可以用环境变量 RECEIPT_MODELS 指向别处，方便 Docker 里挂载只读卷或复用共享缓存。
    model_dir = Path(os.getenv("RECEIPT_MODELS", Path(__file__).parent / "models"))
    # 目录不存在就创建。首次运行时 EasyOCR 会自动下载权重到这个目录，之后离线可用。
    model_dir.mkdir(parents=True, exist_ok=True)
    return easyocr.Reader(
        # ["ch_sim", "en"]：简体中文 + 英文。中文模型负责汉字，英文模型负责字母、数字和符号，
        # 两个都要，否则金额、日期这类数字容易被识别错。
        ["ch_sim", "en"],
        gpu=False,  # 纯 CPU 推理，不依赖 CUDA/MPS，部署到任何机器都能跑
        model_storage_directory=str(model_dir),  # .pth 权重文件位置：
        # craft_mlt_25k.pth 是 CRAFT 文本检测模型（负责找出图里哪里有文字框），
        # zh_sim_g2.pth 是中文识别模型（负责把文字框里的内容转成字符）
        user_network_directory=str(model_dir / "user_network"),  # 自定义词典/网络的存放目录
    )


def recognize_with_confidence(image):
    """返回文字行和 EasyOCR 文本框平均置信度。"""
    with _lock:
        results = reader().readtext(image, detail=1)
    lines = [text for _, text, _ in results]
    scores = [float(score) for _, text, score in results if text.strip()]
    return lines, (sum(scores) / len(scores) if scores else None)


def recognize(image):
    lines, _ = recognize_with_confidence(image)
    return lines


if __name__ == "__main__":
    # 命令行快速试跑：python ocr.py samples/某张小票.jpg
    # 读取字节直接传给 recognize，打印每行识别结果，方便对照图片排查识别质量。
    import sys
    print("\n".join(recognize(Path(sys.argv[1]).read_bytes())))
