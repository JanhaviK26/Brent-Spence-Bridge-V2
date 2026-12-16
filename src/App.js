import React, { useEffect, useState } from 'react';
import { BrowserRouter as Router, Routes, Route, Navigate } from 'react-router-dom';
import axios from 'axios';
import Dashboard from './components/DashboardLayout';
import Home from './components/Home';
import About from './components/About';
import Resources from './components/Resources';
import Contact from './components/Contact';
import Monitor from './components/Monitor';
import EndPier1 from './components/EndPier1';
import EndPier4 from './components/EndPier4';
import Superstructure from './components/Superstructure';
import LowerSuperstructure from './components/LowerSuperstructure';
import Pylon2LeftLeg from './components/Pylon2LeftLeg';
import Pylon2RightLeg from './components/Pylon2RightLeg';
import Pylon3LeftLeg from './components/Pylon3LeftLeg';
import Pylon3RightLeg from './components/Pylon3RightLeg';
import DataaaaAnalysis from './components/DataaaaAnalysis';
import Bridgebot from './components/Bridgebot';

function App() {
  // null while asking the server. Any failure keeps the internal pages hidden;
  // the server also refuses their data (INTERNAL_PAGES in backend/app.py).
  const [internalPages, setInternalPages] = useState(null);

  useEffect(() => {
    axios.get('/api/site-config')
      .then(({ data }) => setInternalPages(data.internalPages === true))
      .catch(() => setInternalPages(false));
  }, []);

  const internal = (page) => {
    if (internalPages === null) return null;
    return internalPages ? page : <Navigate to="/" replace />;
  };

  return (
    <Router>
      <Dashboard internalPages={internalPages === true} />
      <Routes>
        <Route path="/" element={<Home />} />
        <Route path="/about" element={<About />} />
        <Route path="/resources" element={<Resources />} />
        <Route path="/contact" element={<Contact />} />
        <Route path="/monitor" element={<Monitor />}>
          <Route index element={null} />
          <Route path="end-pier-1" element={<EndPier1 />} />
          <Route path="end-pier-4" element={<EndPier4 />} />
          <Route path="superstructure" element={<Superstructure />} />
          <Route path="tower1" element={<LowerSuperstructure />} />
          <Route path="pylon2-left-leg" element={<Pylon2LeftLeg />} />
          <Route path="pylon2-right-leg" element={<Pylon2RightLeg />} />
          <Route path="pylon3-left-leg" element={<Pylon3LeftLeg />} />
          <Route path="pylon3-right-leg" element={<Pylon3RightLeg />} />
        </Route>
        <Route path="/data-analysis" element={internal(<DataaaaAnalysis />)} />
        <Route path="/bridgebot" element={internal(<Bridgebot />)} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Routes>
    </Router>
  );
}

export default App;
