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
    title: "员工在隔离 worktree 里干活",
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
</script>

<template>
  <section class="page about">
    <header class="page-head">
      <div>
        <h1>雁阵 · Super Agent 控制面</h1>
        <p class="page-sub">
          把一件事交给经理，方案、实施与验收都留下记录。甲方是你，经理是 Router，员工是隔离 worktree
          里的编码 agent。
        </p>
      </div>
    </header>

    <ol class="steps">
      <li v-for="(step, index) in STEPS" :key="step.title" class="card step">
        <span class="step__num mono">0{{ index + 1 }}</span>
        <div>
          <h3>{{ step.title }}</h3>
          <p>{{ step.text }}</p>
        </div>
      </li>
    </ol>

    <div class="card guarantees">
      <h2>承诺</h2>
      <ul>
        <li><b>人审是硬闸。</b>方案决定、提交验收与对话只对已登录的人开放；机器令牌做不了这些事。</li>
        <li><b>不自动合入。</b>通过验收只记录结论并释放 worktree，分支留给你合并。</li>
        <li><b>有预算的自主。</b>每个客户请求最多支付 6 次自动启动；用完会停下来向你汇报并请你决定。</li>
        <li><b>失败向上反馈。</b>员工出错时会说清原因与连续失败次数，由经理决定重派、升级还是停止；Watchdog 会记录异常发现。</li>
        <li><b>记忆分域。</b>全局、项目会话、工作项三层可见域，换话题不串记忆；置顶内容优先进入上下文。</li>
        <li><b>本地执行是信任边界。</b>本地 worktree 员工不做沙箱承诺：只指向你信任的仓库。</li>
      </ul>
    </div>

    <p class="about__foot">
      <router-link to="/chat">回到对话 →</router-link>
    </p>
  </section>
</template>

<style scoped>
.about {
  max-width: 880px;
}

.steps {
  display: flex;
  flex-direction: column;
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.step {
  display: flex;
  gap: 14px;
  padding: 14px 16px;
}

.step__num {
  flex: 0 0 auto;
  color: var(--accent);
  font-size: 13px;
  font-weight: 700;
  padding-top: 1px;
}

.step h3 {
  margin: 0 0 4px;
  color: var(--text);
  font-size: 14px;
  font-weight: 650;
}

.step p {
  margin: 0;
  color: var(--muted);
  font-size: 13px;
  line-height: 1.7;
}

.guarantees {
  padding: 16px 18px;
}

.guarantees h2 {
  margin: 0 0 8px;
  color: var(--text);
  font-size: 15px;
  font-weight: 650;
}

.guarantees ul {
  display: flex;
  flex-direction: column;
  gap: 7px;
  margin: 0;
  padding-left: 18px;
  color: var(--text);
  font-size: 13px;
  line-height: 1.7;
}

.about__foot {
  margin: 0;
  font-size: 13px;
}
</style>
