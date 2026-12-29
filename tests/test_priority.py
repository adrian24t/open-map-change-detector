import numpy as np

from open_map_change import detector as D
from open_map_change import recall


def _c(skel, strength, road_score=0.0, score=0.0):
    return {"skeleton_m": skel, "strength": strength, "road_score": road_score, "score": score}


def test_percentile_ranks_average_ties():
    r = D.percentile_ranks([5, 1, 5, 3])
    assert list(np.round(r, 4)) == [0.8333, 0.0, 0.8333, 0.3333]
    assert list(D.percentile_ranks([2.0])) == [0.0]


def test_priority_is_max_of_length_and_low_strength_percentiles():
    cands = [_c(1000, 8), _c(50, -4), _c(20, 9), _c(400, 2)]
    D.assign_priority_scores(cands)
    # longest candidate and weakest-change candidate both reach the top percentile on one cue
    assert cands[0]["priority_score"] == 1.0
    assert cands[1]["priority_score"] == 1.0
    assert cands[2]["priority_score"] < 0.5
    assert sorted(c["priority_rank"] for c in cands) == [1, 2, 3, 4]
    assert all(c["priority_rule"] == D.PRIORITY_RULE for c in cands)
    assert cands[2]["priority_rank"] == 4


def test_priority_does_not_change_road_score():
    cands = [_c(100, 1, road_score=55.5), _c(10, 2, road_score=12.0)]
    D.assign_priority_scores(cands)
    assert [c["road_score"] for c in cands] == [55.5, 12.0]


def test_recall_ranks_by_priority_score_by_default():
    shape = (20, 60)
    seg = {"index": 1, "_ys": np.full(10, 10), "_xs": np.arange(30, 40), "approx_length_m": 100.0}
    ref = {"segments": [seg], "new_mask": np.zeros(shape, bool)}
    ref["new_mask"][10, 30:40] = True
    hit = {"_ys": np.full(10, 10), "_xs": np.arange(30, 40), "priority_score": 0.9, "road_score": 1.0, "score": 0.0}
    miss = [{"_ys": np.array([1]), "_xs": np.array([i]), "priority_score": 0.1, "road_score": 90.0, "score": 1.0}
            for i in range(5)]
    res = recall.score_candidates_against_segments(shape, 10.0, [hit] + miss, ref, top_k=1)
    assert res["rank_by"] == "priority_score" and res["top1_segments_hit"] == 1
    assert res["topk_curve_segments_hit_road_score"]["1"] == 0
    res2 = recall.score_candidates_against_segments(shape, 10.0, [hit] + miss, ref, top_k=1, rank_by="road_score")
    assert res2["top1_segments_hit"] == 0
