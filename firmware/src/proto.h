#pragma once
#include <stddef.h>
#include "model.h"

// 解析桥接服务推来的一行 JSON，成功则整体覆盖 m。
// 帧格式（bridge.wire()）：
//   {"t":"st","q":42,"s":[{"l":"photo-dedupe","s":"work","a":"SHELL",
//                          "d":"rm -rf ./dupes","e":2,"n":1,"m":"sonnet 4.5","x":""}]}
// 解析失败不动模型（宁可显示上一帧，也不要闪成 OFFLINE）。
bool proto_feed(const char *line, Buddy *m);
