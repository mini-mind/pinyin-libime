// libime C-ABI 垫片:把 libime(fcitx5 输入引擎核心,LGPL)的 C++ 类
// 暴露成纯 C 接口,供 ctypes 调用。
//
// ABI 约束:头文件必须与运行库同版本。本机(Ubuntu jammy)运行库为
// libime 1.0.11,头文件来自 tag 1.0.11 源码 checkout(LIBIME_SRC),仓库不含
// libime-dev 包。1.0.11 没有 Correction 纠正 API(1.1.8+ 才有),
// lbi_set_correction 保留符号但为 no-op,与"关闭纠错"的偏好一致。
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
#ifdef LIBIME_SHIM_HAS_CORRECTION
#include <libime/pinyin/pinyincorrectionprofile.h>
#endif
#include <libime/core/userlanguagemodel.h>

#include <cstdio>
#include <cstring>
#include <fstream>
#include <memory>
#include <string>

using namespace libime;

// zstd 帧魔数(28 B5 2F FD):新版 libime 二进制词库(v2,zstd 压缩)的特征头
namespace {
bool looksLikeZstd(const char* file) {
    static const unsigned char MAGIC[4] = {0x28, 0xB5, 0x2F, 0xFD};
    std::ifstream f(file, std::ios::binary);
    unsigned char head[4] = {0, 0, 0, 0};
    if (f.read(reinterpret_cast<char*>(head), sizeof(head))) {
        return std::memcmp(head, MAGIC, sizeof(head)) == 0;
    }
    return false;
}
}  // namespace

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
#ifdef LIBIME_SHIM_HAS_CORRECTION
        // 拼写纠正需要模糊标志位 Correction(官方测试 testpinyinencoder 同款用法);
        // 配合 lbi_set_correction 的 Qwerty 相邻键档案一起生效
        im->setFuzzyFlags(im->fuzzyFlags() | PinyinFuzzyFlag::Correction);
#endif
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

#ifdef LIBIME_SHIM_HAS_CORRECTION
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
#else
// libime 1.0.x 无纠正 API(1.1.8+ 才有):恒为 no-op(返回 0 保持调用方
// 不告警)。
int lbi_set_correction(void* p, int enable) {
    (void)p;
    (void)enable;
    return 0;
}
#endif

// 能力位:bit0 = 支持 Qwerty 相邻键纠正(需 libime >= 1.1.8 且构建时
// 检测到 pinyincorrectionprofile.h)。调用方可忽略;测试据此跳过纠正用例。
int lbi_capability_flags(void) {
#ifdef LIBIME_SHIM_HAS_CORRECTION
    return 1;
#else
    return 0;
#endif
}

// 用户模糊音位掩码(libime PinyinFuzzyFlag,见 src/pinyin_libime/config.py)。
// Inner/InnerShort 是 fcitx5 恒开的内部切分位(如 xian→xi'an 的粘连性歧义),
// 随模糊音一并启用;mask=0 关闭模糊音,恢复 libime 出厂行为(全部 0 位)。
// 1.1.8+ 上不得抹掉拼写纠正位。0=成功,-1=失败。
int lbi_set_fuzzy_flags(void* p, unsigned mask) {
    if (!p) {
        return -1;
    }
    try {
        auto* im = static_cast<PinyinIME*>(p);
        PinyinFuzzyFlags flags(PinyinFuzzyFlag::None);
#ifdef LIBIME_SHIM_HAS_CORRECTION
        if (im->fuzzyFlags().test(PinyinFuzzyFlag::Correction)) {
            flags = flags | PinyinFuzzyFlag::Correction;
        }
#endif
        if (mask) {
            flags = flags | PinyinFuzzyFlags(static_cast<PinyinFuzzyFlag>(mask))
                    | PinyinFuzzyFlag::Inner | PinyinFuzzyFlag::InnerShort;
        }
        im->setFuzzyFlags(flags);
        return 0;
    } catch (...) {
        return -1;
    }
}

// ---------------------------------------------------------------------------
// 状态化上下文(v2 逐字选词):PinyinContext 本身有状态——type/select 之后
// 候选针对剩余拼音重新生成,selectedSentence 累计已选汉字。这是主流"选一个
// 字继续选下一个"体验的 libime 原生支持;无状态 lbi_query 只够整句直出。
// ---------------------------------------------------------------------------

void* lbi_ctx_new(void* im) {
    if (!im) {
        return nullptr;
    }
    try {
        return new PinyinContext(static_cast<PinyinIME*>(im));
    } catch (...) {
        return nullptr;
    }
}

void lbi_ctx_free(void* p) {
    if (p) {
        delete static_cast<PinyinContext*>(p);
    }
}

int lbi_ctx_type(void* p, const char* s) {
    if (!p || !s) {
        return -1;
    }
    try {
        static_cast<PinyinContext*>(p)->type(std::string_view(s));
        return 0;
    } catch (...) {
        return -1;
    }
}

// 删除末字符。jammy 的 fcitx::InputBuffer 没有 backSpace(),用 erase 等价。
int lbi_ctx_backspace(void* p) {
    if (!p) {
        return -1;
    }
    try {
        auto* ctx = static_cast<PinyinContext*>(p);
        const auto n = ctx->size();
        if (n > 0) {
            ctx->erase(n - 1, n);
        }
        return 0;
    } catch (...) {
        return -1;
    }
}

void lbi_ctx_clear(void* p) {
    if (p) {
        try {
            static_cast<PinyinContext*>(p)->clear();
        } catch (...) {
        }
    }
}

// 整段选完后调用:把已选词句写入用户语言模型 bigram 历史(fcitx5 learn 同款)。
// 之后同样的拼音串,该词句路径会被历史加分排到前面——这是"常用语排第一"的
// 正解(词不在词库也能以词组句路径胜出)。返回 1=已学习(selected),
// 0=未整段选中(libime 内部 no-op),-1=异常。
int lbi_ctx_learn(void* p) {
    if (!p) {
        return -1;
    }
    try {
        auto* ctx = static_cast<PinyinContext*>(p);
        ctx->learn();
        return ctx->selected() ? 1 : 0;
    } catch (...) {
        return -1;
    }
}

// 用户语言模型历史持久化(fcitx5 user bigram 同款;跨进程/重启恢复学习成果)。
// load 在 create 后任意时机调用(追加合并);save 随时可调,文件很小。
static UserLanguageModel* userModelOf(void* im) {
    auto* ime = static_cast<PinyinIME*>(im);
    return dynamic_cast<UserLanguageModel*>(ime->model());
}

int lbi_user_model_load(void* im, const char* path) {
    if (!im || !path) {
        return -1;
    }
    try {
        auto* model = userModelOf(im);
        if (!model) {
            return -1;
        }
        std::ifstream in(path, std::ios::binary);
        if (!in) {
            return 0;  // 首次使用没有历史文件,不算错误
        }
        model->load(in);
        return 0;
    } catch (...) {
        return -1;
    }
}

int lbi_user_model_save(void* im, const char* path) {
    if (!im || !path) {
        return -1;
    }
    try {
        auto* model = userModelOf(im);
        if (!model) {
            return -1;
        }
        std::ofstream out(path, std::ios::binary | std::ios::trunc);
        if (!out) {
            return -1;
        }
        model->save(out);
        return 0;
    } catch (...) {
        return -1;
    }
}

// 当前候选(全句 + 前缀词),'\n' 连接写入 out,返回候选数,-1 出错
int lbi_ctx_candidates(void* p, char* out, int cap) {
    if (!p || !out || cap <= 0) {
        return -1;
    }
    try {
        auto* ctx = static_cast<PinyinContext*>(p);
        std::string joined;
        int n = 0;
        for (const auto& c : ctx->candidates()) {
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

int lbi_ctx_select(void* p, int idx) {
    if (!p || idx < 0) {
        return -1;
    }
    try {
        auto* ctx = static_cast<PinyinContext*>(p);
        if (static_cast<size_t>(idx) >= ctx->candidates().size()) {
            return -1;
        }
        ctx->select(static_cast<size_t>(idx));
        return 0;
    } catch (...) {
        return -1;
    }
}

int lbi_ctx_selected(void* p) {
    if (!p) {
        return -1;
    }
    try {
        return static_cast<PinyinContext*>(p)->selected() ? 1 : 0;
    } catch (...) {
        return -1;
    }
}

int lbi_ctx_selected_sentence(void* p, char* out, int cap) {
    if (!p || !out || cap <= 0) {
        return -1;
    }
    try {
        std::snprintf(out, static_cast<size_t>(cap), "%s",
                      static_cast<PinyinContext*>(p)->selectedSentence().c_str());
        return 0;
    } catch (...) {
        return -1;
    }
}

// 混合预编辑:已选汉字 + 剩余拼音(如「各司qizhi」)
int lbi_ctx_preedit(void* p, char* out, int cap) {
    if (!p || !out || cap <= 0) {
        return -1;
    }
    try {
        std::snprintf(out, static_cast<size_t>(cap), "%s",
                      static_cast<PinyinContext*>(p)
                          ->preedit(PinyinPreeditMode::Pinyin)
                          .c_str());
        return 0;
    } catch (...) {
        return -1;
    }
}

// 未选择部分的剩余拼音(云整句查询用)
int lbi_ctx_rest_pinyin(void* p, char* out, int cap) {
    if (!p || !out || cap <= 0) {
        return -1;
    }
    try {
        auto* ctx = static_cast<PinyinContext*>(p);
        const std::string input(ctx->userInput());
        const auto sel = ctx->selectedLength();
        const auto rest = input.substr(sel < input.size() ? sel : input.size());
        std::snprintf(out, static_cast<size_t>(cap), "%s", rest.c_str());
        return 0;
    } catch (...) {
        return -1;
    }
}

// 用户扩展词库(文本格式「汉字 拼音'拼音 [概率]」),载入 1 号槽位
int lbi_load_extra_dict_at(void* im, int idx, const char* file);  // 前置声明(下方定义)
int lbi_load_extra_dict(void* im, const char* file) {
    return lbi_load_extra_dict_at(im, 1, file);
}

// 按槽位加载扩展词库:文本(.txt)或 libime 二进制(.dict,如社区 zhwiki 词库)。
// idx 从 1 起;格式不对/版本不兼容抛异常,fail-closed 返回 -1。
int lbi_load_extra_dict_at(void* im, int idx, const char* file) {
    if (!im || !file || idx < 1) {
        return -1;
    }
    try {
        // 按内容嗅探而非扩展名:zstd 魔数(28 B5 2F FD)→ 二进制,否则文本。
        // 用户词库惯用 extra.dict 文件名但内容是文本,按扩展名会误判。
        const auto format = looksLikeZstd(file) ? PinyinDictFormat::Binary
                                                : PinyinDictFormat::Text;
        static_cast<PinyinIME*>(im)->dict()->load(
            static_cast<size_t>(idx), file, format);
        return 0;
    } catch (...) {
        return -1;
    }
}

}  // extern "C"
