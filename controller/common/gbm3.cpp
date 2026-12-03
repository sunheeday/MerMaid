#include "gbm3.hpp"

#include <chrono>
#include <limits>
#include <stdexcept>

#include "json_min.hpp"
#include "protocol_gen.hpp"
#include "store.hpp"

#if __has_include(<LightGBM/c_api.h>)
#include <LightGBM/c_api.h>
#else
// 헤더 없이 라이브러리만 있을 때 (Mac의 pip lightgbm): 쓰는 함수만, LightGBM 4.6.0 c_api.h와 같은 선언
extern "C" {
typedef void* BoosterHandle;
const char* LGBM_GetLastError();
int LGBM_BoosterCreateFromModelfile(const char* filename, int* out_num_iterations, BoosterHandle* out);
int LGBM_BoosterFree(BoosterHandle handle);
int LGBM_BoosterGetNumFeature(BoosterHandle handle, int* out_len);
int LGBM_BoosterPredictForMat(BoosterHandle handle, const void* data, int data_type, int32_t nrow, int32_t ncol,
                              int is_row_major, int predict_type, int start_iteration, int num_iteration,
                              const char* parameter, int64_t* out_len, double* out_result);
}
#define C_API_DTYPE_FLOAT64 (1)
#define C_API_PREDICT_NORMAL (0)
#endif

namespace mm {

static void check(int rc, const std::string& what) {
    if (rc != 0) throw std::runtime_error(what + ": " + LGBM_GetLastError());
}

Gbm3::Gbm3(const std::string& dir) {
    const auto t0 = std::chrono::steady_clock::now();
    std::string text;
    if (!store::read_file(dir + "/models.json", text)) throw std::runtime_error("cannot read " + dir + "/models.json");
    const json::Value m = json::parse(text);
    if (!m.has("kind") || m.at("kind").string() != "gbm3") throw std::runtime_error(dir + ": not a gbm3 model");
    const auto& in = m.at("inputs").arr;
    if (in.size() < 2 || in.back().string() != "device") throw std::runtime_error("gbm3: inputs must end with \"device\"");
    for (size_t i = 0; i + 1 < in.size(); i++) {
        int c = -1;
        for (int f = 0; f < proto::kNumFeatures; f++)
            if (in[i].string() == proto::kFeatureNames[f]) c = f;
        if (c < 0) throw std::runtime_error("gbm3: input " + in[i].string() + " is not in the protocol feature order");
        cols_.push_back(c);
    }
    const std::string path = dir + "/" + m.at("files").at("model").string();
    check(LGBM_BoosterCreateFromModelfile(path.c_str(), &iters_, &h_), "load " + path);
    int nf = 0;
    check(LGBM_BoosterGetNumFeature(h_, &nf), "num features");
    if (nf != n_inputs())
        throw std::runtime_error(path + ": model has " + std::to_string(nf) + " features, models.json lists " +
                                 std::to_string(n_inputs()));
    load_ms_ = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
}

Gbm3::~Gbm3() {
    if (h_) LGBM_BoosterFree(h_);
}

std::vector<Risk> Gbm3::predict(const double* X, int n) const {
    const int k = n_inputs(), rows = n * kHeads;
    std::vector<double> A(static_cast<size_t>(rows) * static_cast<size_t>(k));
    for (int r = 0; r < n; r++)
        for (int j = 0; j < kHeads; j++) {
            double* a = &A[static_cast<size_t>(r * kHeads + j) * static_cast<size_t>(k)];
            for (size_t i = 0; i < cols_.size(); i++) a[i] = X[static_cast<size_t>(r) * proto::kNumFeatures + cols_[i]];
            a[k - 1] = j;
        }
    std::vector<double> p(static_cast<size_t>(rows));
    int64_t len = 0;
    check(LGBM_BoosterPredictForMat(h_, A.data(), C_API_DTYPE_FLOAT64, rows, k, 1, C_API_PREDICT_NORMAL, 0, -1, "", &len,
                                    p.data()),
          "predict");
    if (len != rows) throw std::runtime_error("gbm3 predict: unexpected output length");
    const double nan = std::numeric_limits<double>::quiet_NaN();
    std::vector<Risk> out(static_cast<size_t>(n));
    for (int r = 0; r < n; r++)
        out[static_cast<size_t>(r)] = {p[static_cast<size_t>(r * kHeads)], p[static_cast<size_t>(r * kHeads + 1)],
                                       p[static_cast<size_t>(r * kHeads + 2)], nan, nan};
    return out;
}

}  // namespace mm
