import { Route, Routes } from 'react-router-dom'
import { SiteLayout } from './components/SiteLayout'
import { guidePath } from './content/recording'
import { ChangelogPage } from './pages/ChangelogPage'
import { DocsPage } from './pages/DocsPage'
import { HomePage } from './pages/HomePage'
import { NotFoundPage } from './pages/NotFoundPage'
import { RecordingGuide } from './pages/RecordingGuide'
import './styles/site.css'

export default function App() {
  return (
    <Routes>
      <Route element={<SiteLayout />}>
        <Route index element={<HomePage />} />
        <Route path="/docs" element={<DocsPage />} />
        <Route path="/changelog" element={<ChangelogPage />} />
        <Route path={guidePath} element={<RecordingGuide />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  )
}
