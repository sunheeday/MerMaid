// gbm3 모델을 차의 코드(controller/common/gbm3.cpp)로 돌린다: Python(ml/personal/gate.py)과 확률이 같은지 확인용.
//   gbm3_predict <models 폴더> <X.bin>      X.bin = n x 52 float64 (protocol 순서, 행 우선)
// 출력: 행마다 "p_fan p_ambient p_dots" (%.17g)
#include <cstdio>
#include <fstream>
#include <iostream>
#include <vector>

#include "gbm3.hpp"
#include "protocol_gen.hpp"

int main(int argc, char** argv) {
    if (argc != 3) {
        std::fprintf(stderr, "usage: gbm3_predict MODELS_DIR X.bin\n");
        return 2;
    }
    try {
        mm::Gbm3 g(argv[1]);
        std::ifstream f(argv[2], std::ios::binary);
        std::vector<char> b((std::istreambuf_iterator<char>(f)), std::istreambuf_iterator<char>());
        const size_t row = sizeof(double) * mm::proto::kNumFeatures;
        if (b.size() % row) throw std::runtime_error("X.bin size is not a multiple of 52 doubles");
        const int n = static_cast<int>(b.size() / row);
        std::vector<double> X(b.size() / sizeof(double));
        std::copy(b.begin(), b.end(), reinterpret_cast<char*>(X.data()));
        for (const auto& p : g.predict(X.data(), n)) std::printf("%.17g %.17g %.17g\n", p[0], p[1], p[2]);
    } catch (const std::exception& ex) {
        std::fprintf(stderr, "gbm3_predict: %s\n", ex.what());
        return 1;
    }
    return 0;
}
