# ToA_5G 项目约定

只有用户明确说明已有实机设备，并授权进行当前实验，才执行实采或射频收发。默认使用离线验证。涉及 5G 或北斗实验、IQ 采集与回放、B210/SDR 联调时，读取项目技能 [toa-5g-experiments](.agents/skills/toa-5g-experiments/SKILL.md)。

后续设计与打包按[双机实验平台集成验收目标](src/5G/docs/integration_acceptance.md)考虑终端兼容 Windows 和 Linux、两端实时调节收发增益、交付阶段优先采用 C、常用实验参数与模式免重新编译。调试阶段允许 Python 原型。
