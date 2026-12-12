"""预览渲染：用真实照片模式重新渲染已批准的 11 句，产出对比视频。

复用 production.py 的 manifest 和 chart 提取逻辑，直接调 video.render()。
输出到 runs/paris-live14/preview-photo/ 目录。
"""
import sys
import json
from pathlib import Path

sys.path.insert(0, ".")
from news_agent import video
from news_agent.episode import EpisodeStore
from news_agent.production import supported_share, supported_score, supported_game_score

RUNS = Path("runs/paris-live14")
REV = "21df995fb2e24f0297dc0d003b8ab7bb"

def main():
    store = EpisodeStore(RUNS)
    manifest = store.manifest(REV)
    revision = manifest["revision"]
    topic = store.connection.execute(
        "SELECT topic FROM episode WHERE id=?", (revision["episode_id"],)).fetchone()[0]
    checked = revision["checked_at"]

    sources = {}
    sentences = []
    for sentence in manifest["sentences"]:
        source_ids = []
        for claim in sentence["claims"]:
            for evidence in claim["evidence"]:
                if evidence["stance"] != "supports":
                    continue
                source_id = evidence["source_id"]
                sources[source_id] = {"id": source_id, "publisher": evidence["publisher"] or "来源"}
                if source_id not in source_ids:
                    source_ids.append(source_id)
        chart = (supported_share(sentence) or supported_score(sentence)
                 or supported_game_score(sentence))
        sentences.append({"text": sentence["text"], "source_ids": source_ids, "chart": chart})

    print(f"主题: {topic}")
    print(f"句子数: {len(sentences)}, 来源数: {len(sources)}")
    for i, s in enumerate(sentences, 1):
        photo = video.pick_photo(s["text"], RUNS, i)
        tag = f"照片:{photo.name}" if photo else "数据卡"
        print(f"  句{i}: {s['text'][:22]}... [{tag}]")

    out = RUNS / "preview-photo"
    out.mkdir(parents=True, exist_ok=True)
    video.render(out, topic, checked, sentences, list(sources.values()), 90, "zh-CN-XiaoxiaoNeural")
    print(f"\n预览视频已生成: {out / 'news.mp4'}")

if __name__ == "__main__":
    main()
