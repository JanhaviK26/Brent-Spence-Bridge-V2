import React, { useState } from 'react';
import { Link } from 'react-router-dom';

const NavItem = ({ to, children }) => {
  const [hovered, setHovered] = useState(false);
  return (
    <Link
      to={to}
      onMouseEnter={() => setHovered(true)}
      onMouseLeave={() => setHovered(false)}
      style={{ ...linkStyle, color: hovered ? '#FFD700' : 'white' }}
    >
      {children}
    </Link>
  );
};

const DashboardLayout = ({ internalPages }) => (
  <div style={styles.header}>
    <Link to="/" style={styles.logoLink}>
      <img
        src="/brentspence.png"
        alt="Brent Spence"
        style={{ height: '40px', width: 'auto' }}
      />
    </Link>
    <nav style={{ display: 'flex', gap: '1.5rem', overflowX: 'auto', whiteSpace: 'nowrap' }}>
      <NavItem to="/">Home</NavItem>
      <NavItem to="/about">About</NavItem>
      <NavItem to="/resources">Resources</NavItem>
      <NavItem to="/monitor">Monitor</NavItem>
      {internalPages && <NavItem to="/data-analysis">Data Analysis</NavItem>}
      {internalPages && <NavItem to="/bridgebot">Bridgebot</NavItem>}
      <NavItem to="/contact">Contact Us</NavItem>
    </nav>
  </div>
);

const styles = {
  header: {
    height: '60px',
    backgroundColor: '#353849',
    color: 'white',
    display: 'flex',
    alignItems: 'center',
    padding: '0 2rem',
    position: 'fixed',
    top: 0,
    left: 0,
    width: '100%',
    zIndex: 1000,
    boxShadow: '0 2px 5px rgba(0, 0, 0, 1)',
  },
  logoLink: {
    display: 'flex',
    alignItems: 'center',
    marginRight: '2rem',
    flexShrink: 0,
    textDecoration: 'none',
  },
};

const linkStyle = {
  textDecoration: 'none',
  fontSize: '1rem',
};

export default DashboardLayout;
