<script setup lang="ts">
import { useRouter } from "vue-router";
import { useConsoleStore } from "../store";

const router = useRouter();
const store = useConsoleStore();
</script>

<template>
  <section class="about">
    <header class="about__head">
      <h2>Skein 是什么</h2>
      <button type="button" class="ghost" @click="router.push('/inbox')">
        {{ store.connected ? "回到今日 →" : "返回登录页 →" }}
      </button>
    </header>

    <p class="about__lead">把真实用户反馈，变成可验收的修复。</p>
    <p class="about__sub">
      不是聊天机器人，也不是工单后台。Skein 从真实反馈出发，调度节点上的编码 Agent
      完成修复并交付分支，最后由人验收。
    </p>

    <section class="about__block">
      <h3>一条反馈会经历什么</h3>
      <ol class="flow">
        <li><b>采集</b><span>帖子、评论、对话等外部消息进入事件流。</span></li>
        <li><b>准入</b><span>程序先判断：忽略、只记账、还是处理。</span></li>
        <li><b>建单</b><span>同一线索归并，去重后生成工单。</span></li>
        <li><b>派工</b><span>派给节点上隔离的 Agent 会话执行。</span></li>
        <li><b>交付</b><span>分支、提交、diffstat、自测总结回到控制面，并开出草稿 PR。</span></li>
        <li><b>验收</b><span>人决定通过或驳回；系统不自行合入。</span></li>
      </ol>
    </section>

    <section class="about__block">
      <h3>三个工作面</h3>
      <dl class="areas">
        <dt>今日</dt><dd>现在要我做什么：编队图、待验收、待派、卡住的工单。</dd>
        <dt>工单</dt><dd>每张工单从哪来、谁在做、走到哪一步。</dd>
        <dt>运行</dt><dd>总览拓扑、节点、Worker 会话、事件流、信号。</dd>
      </dl>
    </section>

    <section class="about__block">
      <h3>不做什么</h3>
      <ul class="not">
        <li>不自行合入、不代替人做上线决定；分支和 PR 由人处理。</li>
        <li>不内置登录系统：控制台只信任部署方配置的外部鉴权接口、反代身份头或插件。</li>
        <li>不做监控大盘；指标只保留能直接指向动作的。</li>
      </ul>
    </section>

    <p class="about__foot">
      完整定义见仓库 <code>docs/architecture.md</code>。
    </p>
  </section>
</template>

<style scoped>
.about {
  max-width: 760px;
  min-width: 0;
  margin: 0 auto;
}

.about__head {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 16px;
}

.about__head h2 {
  margin: 0;
  color: var(--text);
  font-family: var(--serif);
  font-size: 28px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.35;
}

.ghost {
  flex: 0 0 auto;
  padding: 4px 0;
  border: none;
  background: transparent;
  color: var(--accent);
  font: 500 13px/1.4 var(--sans);
  letter-spacing: 0;
  cursor: pointer;
}

.ghost:hover {
  text-decoration: underline;
}

.ghost:focus-visible {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}

.about__lead {
  margin: 18px 0 6px;
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
  letter-spacing: 0;
  line-height: 1.7;
}

.about__sub {
  max-width: none;
  margin: 0;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.7;
}

.about__block {
  margin-top: 28px;
  padding: 0;
  border: none;
}

.about__block h3 {
  margin: 0 0 12px;
  color: var(--text);
  font-family: var(--sans);
  font-size: 15px;
  font-weight: 600;
  letter-spacing: 0;
}

.flow {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
  margin: 0;
  padding: 0;
  list-style: none;
  counter-reset: flow;
}

@media (max-width: 900px) {
  .flow {
    grid-template-columns: minmax(0, 1fr);
  }
}

.flow li {
  display: flex;
  flex-direction: column;
  gap: 4px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  counter-increment: flow;
}

.flow li::before {
  content: counter(flow, decimal-leading-zero);
  color: var(--accent);
  font-family: var(--mono);
  font-size: 12px;
  letter-spacing: 0;
}

.flow b {
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.flow span {
  color: var(--muted);
  font-size: 14px;
  line-height: 1.7;
}

.areas {
  display: grid;
  grid-template-columns: 72px minmax(0, 1fr);
  gap: 10px 16px;
  margin: 0;
  padding: 16px;
  border: 1px solid var(--line);
  border-radius: 10px;
  background: var(--bg-elevated);
  box-shadow: var(--shadow-1);
  font-size: 14px;
}

.areas dt {
  color: var(--text);
  font-size: 14px;
  font-weight: 600;
}

.areas dd {
  margin: 0;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.7;
}

.not {
  margin: 0;
  padding: 4px 0 0 18px;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.7;
}

.about__foot {
  margin-top: 28px;
  color: var(--muted);
  font-size: 14px;
  line-height: 1.7;
}

code {
  padding: 1px 6px;
  border-radius: 6px;
  background: var(--bg-sunken);
  color: var(--text);
  font-family: var(--mono);
  font-size: 12.5px;
}
</style>
