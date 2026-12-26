# openGauss 的 JDBC 双精度特殊值在文本解析时失败

**版本**　[修前 2d13022 的 float.cpp](https://github.com/opengauss-mirror/openGauss-server/blob/2d130223a5b527c7829e20f6dddfce70af3f97de/src/common/backend/utils/adt/float.cpp#L635-L706) → [上游修复 ddeeea6](https://github.com/opengauss-mirror/openGauss-server/commit/ddeeea67f3a8c0fdcec13ec7f3be8faf2169d9a9)。范围按提交界定。

**症状**　开启 `enable_binary_special_o_format` 后，交互客户端能显示结果，但 Java 按文本转换双精度特殊值时抛出 `NumberFormatException`。普通有限数正常。

**定位**　核对 `float8out` 输出字节、会话开关及 `application_name`。修前兼容分支把三种特殊值写成 `Nan`、`Inf`、`-Inf`，JDK 17 的 `Double.parseDouble` 接受的对应拼写是 `NaN`、`Infinity`、`-Infinity`。故障点在服务端文本输出与客户端解析之间。有限数精度设置、数据库输入函数和二进制传输走其他路径。

**判别与评审**　上游在 `builtins.h` 声明 `is_req_from_jdbc()`，按应用名精确匹配 `PostgreSQL JDBC Driver`，匹配时绕过兼容拼写。对照开关关闭、近似标签、空标签、非 JDBC 客户端、单精度和普通数。连接标签可改写，不能据此认定驱动身份。

**证据范围**　提取浮点输出函数并模拟会话属性，50 组文本对照中有 10 组额外调用 Java 双精度解析。修前三种特殊值失败，候选 50 组通过。候选使用局部辅助函数，未验证完整 openGauss 编译、服务端集成或真实 JDBC 报文。上游提交是合入评审依据。
