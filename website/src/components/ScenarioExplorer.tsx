import { useState } from 'react'
import { MessageCircle, Quote } from 'lucide-react'
import { scenarios } from '../content/site'
import { PreviewTabs } from './PreviewTabs'

export function ScenarioExplorer() {
  const [index, setIndex] = useState(0)
  const example = scenarios[index]
  return (
    <section className="section stories" id="scenarios" aria-labelledby="scenario-title" data-reveal>
      <div className="container">
        <div className="story-intro">
          <h2 id="scenario-title">每个答案，都能回到原话</h2>
          <PreviewTabs name="scenario" className="segmented scenario-tabs" label="使用场景"
            items={scenarios} active={index} onSelect={setIndex} />
        </div>
        <div key={example.id} className="story-panel fade-in" id="scenario-panel" role="tabpanel" tabIndex={0}
          aria-labelledby={'scenario-tab-' + example.id}>
          <div>
            <h3>{example.title}</h3>
            <p>{example.description}</p>
          </div>
          <div className="example">
            <strong><MessageCircle size={16} />AI 回答示例</strong>
            <p>{example.answer}</p>
            <details open>
              <summary>{example.source}</summary>
              <blockquote><Quote size={16} />{example.evidence}</blockquote>
            </details>
          </div>
        </div>
      </div>
    </section>
  )
}
