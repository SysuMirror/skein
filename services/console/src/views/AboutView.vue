<script setup lang="ts">
import Icon from "../components/Icon.vue";

const STEPS = [
  { title: "描述需求", text: "在对话里告诉调度助手要做什么。一个对话可以同时跟进多个项目。" },
  { title: "确认项目", text: "助手会选择或创建项目并拆分任务。你也可以在输入框下方关联已有项目。" },
  { title: "跟踪执行", text: "打开后台追踪，按项目查看任务。点某次执行，可以查看它的进展和失败原因。" },
  { title: "补充要求", text: "消息默认交给调度助手。有可用的执行会话时，可切换收件人，向本对话订阅的全部执行会话发送一次补充说明。" },
  { title: "审批和验收", text: "需本人审批的方案要在审批卡或任务页明确选择，聊天消息不会代替审批。方案超出范围时，请退回修改或驳回。实施后，在任务页验收当前提交。" },
];

const GUARANTEES = [
  {
    title: "人工确认",
    text: "方案决定、提交验收与对话只对已登录的人开放；机器令牌做不了这些事。",
  },
  {
    title: "验收与合入",
    text: "验收前请核对按钮说明。已配置集成交付的项目通过后会合入集成分支，发布到生产环境需要另行确认。",
  },
  {
    title: "自动启动次数",
    text: "每个请求最多允许 6 次自动启动；用完会停下来向你汇报并请你决定。",
  },
  {
    title: "失败向上反馈",
    text: "执行异常和巡检结果会出现在动态页。",
  },
  {
    title: "记忆范围",
    text: "全局、项目、任务三层可见域，换话题不串记忆；置顶内容优先进入上下文。",
  },
  {
    title: "工作区隔离",
    text: "本地工作区只隔离文件改动。需要更强隔离时，可由管理员配置容器或远程执行。",
  },
];
</script>

<template>
  <section class="page about">
    <header class="about__hero">
      <span class="about__mark" aria-hidden="true">
        <Icon name="flock" :size="32" />
      </span>
      <h1>雁阵使用说明</h1>
      <p class="about__lead">
        调度助手（Router）负责对话和任务分配，执行会话（Worker）负责在独立工作区中完成任务。
      </p>
    </header>

    <section class="about__section">
      <h2 class="section-title">工作方式</h2>
      <ol class="steps">
        <li v-for="(step, index) in STEPS" :key="step.title" class="card step">
          <span class="step__num mono">0{{ index + 1 }}</span>
          <div>
            <h3>{{ step.title }}</h3>
            <p>{{ step.text }}</p>
          </div>
        </li>
      </ol>
    </section>

    <section class="about__section">
      <h2 class="section-title">承诺</h2>
      <div class="guarantees">
        <article v-for="item in GUARANTEES" :key="item.title" class="card guarantee">
          <span class="guarantee__mark" aria-hidden="true">
            <Icon name="check" :size="14" />
          </span>
          <h3>{{ item.title }}</h3>
          <p>{{ item.text }}</p>
        </article>
      </div>
    </section>

    <p class="about__foot">
      <router-link to="/chat" class="btn btn--primary">
        回到对话
        <Icon name="next" :size="17" />
      </router-link>
    </p>
  </section>
</template>

<style scoped>
.about {
  max-width: 960px;
  padding-top: 8px;
}

.about__hero {
  position: relative;
  padding: 28px 30px;
  border: 1px solid var(--line);
  border-radius: var(--radius-lg);
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
}

.about__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 52px;
  height: 52px;
  margin-bottom: 14px;
  border-radius: 16px;
  background: var(--accent-soft);
}

.about__hero h1 {
  margin: 0;
  font-size: 27px;
  font-weight: 750;
  letter-spacing: -0.025em;
}

.about__lead {
  margin: 10px 0 0;
  max-width: 660px;
  color: var(--muted);
  font-size: 13.5px;
  line-height: 1.75;
}

.about__section {
  display: flex;
  flex-direction: column;
  gap: 11px;
}

.steps {
  display: flex;
  flex-direction: column;
  gap: 9px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.step {
  display: flex;
  gap: 15px;
  padding: 14px 16px;
}

.step__num {
  flex: 0 0 auto;
  padding-top: 2px;
  color: var(--accent);
  font-size: 12px;
  font-weight: 750;
}

.step h3 {
  margin: 0 0 4px;
  color: var(--text);
  font-size: 14px;
  font-weight: 680;
}

.step p {
  margin: 0;
  color: var(--muted);
  font-size: 12.8px;
  line-height: 1.7;
}

.guarantees {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
  gap: 10px;
}

.guarantee {
  padding: 14px 15px;
}

.guarantee__mark {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 25px;
  height: 25px;
  margin-bottom: 8px;
  border-radius: 8px;
  background: var(--ok-soft);
  color: var(--ok);
}

.guarantee h3 {
  margin: 0 0 5px;
  color: var(--text);
  font-size: 13px;
  font-weight: 680;
}

.guarantee p {
  margin: 0;
  color: var(--muted);
  font-size: 12.3px;
  line-height: 1.65;
}

.about__foot {
  margin: 2px 0 0;
  display: flex;
  justify-content: flex-start;
}

.about__foot a:hover {
  text-decoration: none;
}

@media (max-width: 640px) {
  .about__hero {
    padding: 22px 20px;
  }
}
</style>
