import { useState } from 'react'
import { scenarios } from '../content/site'
import { Icon } from './Icon'
import { PreviewTabs } from './PreviewTabs'

export function ScenarioExplorer() {
  const [index, setIndex] = useState(0)
  const scenario = scenarios[index]

  return (
    <div className="scenario-explorer">
      <PreviewTabs name="scenario" className="scenario-tabs" label="会议场景"
        items={scenarios} active={index} onSelect={setIndex} />
      <div className="scenario-panel" id="scenario-panel" role="tabpanel" tabIndex={0}
        aria-labelledby={`scenario-tab-${scenario.id}`}>
        <div className="scenario-panel__copy">
          <h3>{scenario.title}</h3>
          <p>{scenario.description}</p>
          <ul>
            {scenario.steps.map((step) => (
              <li key={step}><Icon name="circle-check" size={17} />{step}</li>
            ))}
          </ul>
        </div>
        <div className="scenario-evidence" key={scenario.id}>
          <div className="scenario-evidence__top">
            <span><Icon name="message-square-more" size={17} /> 询问 AI</span>
            <div className="mini-wave" aria-hidden="true">
              {Array.from({ length: 18 }, (_, i) => <i key={i} />)}
            </div>
            <span>对话示例</span>
          </div>
          <div className="scenario-evidence__question">
            <span>回答</span>
            <strong>{scenario.answer}</strong>
          </div>
          <details className="scenario-evidence__source" open>
            <summary><Icon name="scan-search" size={17} />{scenario.source}</summary>
            <p>{scenario.evidence}</p>
          </details>
        </div>
      </div>
    </div>
  )
}
