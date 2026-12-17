# 共享工作模型

从当前项目使用 `%AGENTHUB_HOME%\AH.cmd workers` 子命令（将 `AGENTHUB_HOME` 配置为 AgentHub 安装目录），WSL 入口为 agenthub workers。所有客户端共享 %USERPROFILE%\.agenthub-lean\workers.json。用户只需自然语言表达意图。修改前查看 list，修改后再次回读。不要展示密钥。仅在用户允许接入和发送数据的范围内操作。

- list 查看清单。内置 intl-flash、intl-deepseek、cn-flash、cn-deepseek、agy、opencode。
- disable 名称 暂停。enable 名称 恢复。reset 内置名 重置覆盖项。remove 自定义名 删除自定义配置，不删除软件。
- set 名称 --priority 5 --roles simple complex 调整优先级和角色。角色可选 simple、complex、review、plan。数字越小越优先，默认国际版 10、国内 30、外接 50、AGY 70、OpenCode 90。仅设置需要变更的参数。
- add 名称 --model 模型ID --url 完整地址 --priority 5 --roles simple complex。支持 OpenAI 兼容的 HTTPS 或本机 HTTP 接口，地址以 /chat/completions 结束。若需认证，追加 --key-env AGENTHUB_WORKER_大写名称，使用已经由用户配置的环境变量，不传密钥值。新增后先在获准的最小样例上用 workers 数组限定该模型单独验证。新协议需要单独实现适配器。

全局偏好在 policy.json。free_first 为默认，cn_first 或 history 可选。只对下一次派单生效，已提交调用不能撤回。切换不保证免费。check、stats 和 meter 不要求新模型调用。
