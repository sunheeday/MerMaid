// gbm3 모델 (그림 B의 Few-shot model → Gate가 고른 차별 LightGBM, ml/personal/gate.py): LightGBM 하나에
// [protocol enabled 칸들, 장치 번호] 를 장치마다 한 번씩 넣어 [P(fan), P(ambient), P(dots)] = 앞으로 5분 안에 켤 확률.
// 출력 뜻은 V3 문맥 모델(response3)과 같아 P4는 같은 길을 쓴다 (RISK_RESPONSE3, 4·5번째 칸 NaN).
//   DIR/models.json  {"kind": "gbm3", "inputs": [피처 이름..., "device"], "files": {"model": "model.txt"}}
// 입력 이름이 protocol(kFeatureNames)에 없거나 모델의 피처 수와 다르면 시작을 거부한다.
// lib_lightgbm 4.6.0 C API를 그대로 쓴다 (P3 V1과 같은 라이브러리).
#pragma once
#include <string>
#include <vector>

#include "policy.hpp"  // Risk

namespace mm {

class Gbm3 {
public:
    static constexpr int kHeads = 3;
    explicit Gbm3(const std::string& model_dir);
    ~Gbm3();
    Gbm3(const Gbm3&) = delete;
    Gbm3& operator=(const Gbm3&) = delete;

    // X: n x kNumFeatures 행 우선 float64 (P3의 입력 그대로, disabled 칸은 NaN). 결과 행마다 [fan, ambient, dots, NaN, NaN]
    std::vector<Risk> predict(const double* X, int n) const;
    int n_inputs() const { return static_cast<int>(cols_.size()) + 1; }
    double load_ms() const { return load_ms_; }
    int iterations() const { return iters_; }

private:
    void* h_ = nullptr;
    std::vector<int> cols_;  // 모델 입력 i(장치 칸 앞) = protocol 칸 cols_[i]
    int iters_ = 0;
    double load_ms_ = 0;
};

}  // namespace mm
