import { createRoot } from 'react-dom/client';
import HomePage, { type HomeProps } from './pages/HomePage';

declare global {
  interface Window {
    workforceHome: HomeProps;
  }
}

createRoot(document.getElementById('root')!).render(<HomePage {...window.workforceHome} />);
