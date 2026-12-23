<script setup lang="ts">
const STEPS = [
  {
    title: "在对话里说清要做什么",
    text: "每个对话是你和 Router 的一对一通道；一个对话可以同时挂着多个项目会话，你在一个地方掌控多件事。",
  },
  {
    title: "Router 路由到项目会话",
    text: "Router 把请求归到对应的项目会话（S-XXXXXX），在会话里登记工作项；需要时先让员工交回方案，你批准、退回修改或拒绝。",
  },
  {
    title: "员工在隔离环境里干活",
    text: "同一个工作项绑定同一个员工会话；提交前跑验证与范围检查，排队中的指示会在员工收件箱里等下一个运行边界。",
  },
  {
    title: "及时上报，主动反馈",
    text: "员工的上报、失败与停摆会进入跨对话待办；Pulse 定时扫描，把需要你决定或验收的事推给相关对话。",
  },
  {
    title: "你验收",
    text: "通过、驳回或退回修改。验证失败或改动超出范围时门禁会拦截，确需通过必须显式越过并留说明；Skein 从不自动合入。",
  },
];

const GUARANTEES = [
  {
    title: "人审是硬闸",
    text: "方案决定、提交验收与对话只对已登录的人开放；机器令牌做不了这些事。",
  },
  {
    title: "不自动合入",
    text: "通过验收只记录结论并释放工作区，分支留给你合并。",
  },
  {
    title: "有预算的自主",
    text: "每个客户请求最多支付 6 次自动启动；用完会停下来向你汇报并请你决定。",
  },
  {
    title: "失败向上反馈",
    text: "员工出错时会说清原因与连续失败次数；Watchdog 记录异常发现，Router 主动纠正失败动作。",
  },
  {
    title: "记忆分域",
    text: "全局、项目会话、工作项三层可见域，换话题不串记忆；置顶内容优先进入上下文。",
  },
  {
    title: "本地执行是信任边界",
    text: "本地 worktree 是卫生隔离；需要更强边界时切到容器或端侧 daemon，凭据永不进入模型上下文。",
  },
];
</script>

<template>
  <section class="page about">
    <header class="about__hero">
      <span class="about__mark" aria-hidden="true">
        <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
          <path d="M3.5 15.5 8.2 10.6l4.8 5" />
          <path d="M10.6 9.2 15 5.2l5 4" />
          <path d="M5 19.5h14" />
        </svg>
      </span>
      <p class="eyebrow">About Skein</p>
      <h1>雁阵 · Super Agent 控制面</h1>
      <p class="about__lead">
        把一件事交给经理，方案、实施与验收都留下记录。甲方是你，经理是 Router，员工是隔离工作区里的编码 agent。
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
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">
              <path d="M3 8.4 6.3 11.5 13 4.5" />
            </svg>
          </span>
          <h3>{{ item.title }}</h3>
          <p>{{ item.text }}</p>
        </article>
      </div>
    </section>

    <p class="about__foot">
      <router-link to="/chat" class="btn btn--primary">
        回到对话
        <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M3 8h9M8.5 4.5 12 8l-3.5 3.5" />
        </svg>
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
  background:
    radial-gradient(60% 120% at 0% 0%, color-mix(in srgb, var(--accent) 12%, transparent), transparent 70%),
    radial-gradient(50% 100% at 100% 20%, color-mix(in srgb, var(--accent-2) 9%, transparent), transparent 70%),
    var(--bg-elevated);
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
  background: linear-gradient(140deg, #5668f0, #8b6df0 58%, #cf6b45);
  color: #fff;
  box-shadow: 0 10px 24px -12px rgba(86, 104, 240, 0.8);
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
