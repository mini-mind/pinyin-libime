// libime C-ABI 垫片:把 libime(fcitx5 输入引擎核心,LGPL)的 C++ 类
// 暴露成纯 C 接口,供 ctypes 调用。
//
// ABI 约束:头文件必须与运行库同版本(libime 1.1.14,Ubuntu resolute
// 的 libimepinyin0/libimecore0)。头文件来自源码 checkout,仓库不含
// libime-dev 包。
//
// 接口:
//   void* lbi_create(const char* sys_dict, const char* lm_file);
//       创建引擎;失败返回 NULL。
//   void  lbi_destroy(void* im);
//   int   lbi_query(void* im, const char* pinyin, char* out, int cap);
//       整句转换;候选以 '\n' 连接写入 out,返回候选个数,-1 出错。
//   int   lbi_last_preedit_len(void* im);
//       保留接口(未用)。
//
// 全部函数吞异常(fail-closed),引擎进程崩了会被 ibus-daemon 记住。
#include <libime/pinyin/pinyinime.h>
#include <libime/pinyin/pinyincontext.h>
#include <libime/pinyin/pinyindictionary.h>
#include <libime/pinyin/pinyincorrectionprofile.h>
#include <libime/core/userlanguagemodel.h>

#include <cstdio>
#include <memory>
#include <string>

using namespace libime;

extern "C" {

void* lbi_create(const char* sys_dict_file, const char* lm_file) {
    try {
        auto dict = std::make_unique<PinyinDictionary>();
        dict->load(PinyinDictionary::SystemDict, sys_dict_file,
                   PinyinDictFormat::Binary);
        auto model = std::make_unique<UserLanguageModel>(lm_file);
        auto* im = new PinyinIME(std::move(dict), std::move(model));
        // 默认 nbest 偏保守,拉高候选覆盖(词组+整句都进 lattice)
        im->setNBest(10);
        // 拼写纠正需要模糊标志位 Correction(官方测试 testpinyinencoder 同款用法);
        // 配合 lbi_set_correction 的 Qwerty 相邻键档案一起生效
        im->setFuzzyFlags(im->fuzzyFlags() | PinyinFuzzyFlag::Correction);
        return im;
    } catch (...) {
        return nullptr;
    }
}

void lbi_destroy(void* p) {
    if (p) {
        delete static_cast<PinyinIME*>(p);
    }
}

int lbi_query(void* p, const char* pinyin, char* out, int cap) {
    if (!p || !pinyin || !out || cap <= 0) {
        return -1;
    }
    try {
        auto* im = static_cast<PinyinIME*>(p);
        PinyinContext ctx(im);
        ctx.type(std::string_view(pinyin));
        const auto& cands = ctx.candidates();
        std::string joined;
        int n = 0;
        for (const auto& c : cands) {
            std::string s = c.toString();
            if (s.empty()) {
                continue;
            }
            const auto need = joined.size() + s.size() + 2;
            if (need > static_cast<size_t>(cap)) {
                break;
            }
            if (!joined.empty()) {
                joined.push_back('\n');
            }
            joined += s;
            ++n;
        }
        std::snprintf(out, static_cast<size_t>(cap), "%s", joined.c_str());
        return n;
    } catch (...) {
        return -1;
    }
}

int lbi_last_preedit_len(void*) {
    return 0;
}

// 拼写纠正开关:enable=1 时启用内置 Qwerty 相邻键纠正档案
// (如 nuhao→nihao 一类错位);0 关闭。0=成功,-1=失败。
int lbi_set_correction(void* p, int enable) {
    if (!p) {
        return -1;
    }
    try {
        auto* im = static_cast<PinyinIME*>(p);
        if (enable) {
            im->setCorrectionProfile(std::make_shared<const PinyinCorrectionProfile>(
                BuiltinPinyinCorrectionProfile::Qwerty));
        } else {
            im->setCorrectionProfile(nullptr);
        }
        return 0;
    } catch (...) {
        return -1;
    }
}

}  // extern "C"
