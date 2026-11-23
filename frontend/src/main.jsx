import React from "react";
import ReactDOM from "react-dom/client";
import { BrowserRouter, NavLink, Route, Routes } from "react-router-dom";
import Chat from "./pages/Chat.jsx";
import Admin from "./pages/Admin.jsx";
import "./styles.css";

function Layout() {
  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="logo">∑</span> Academic Agent
        </div>
        <nav>
          <NavLink to="/" end>Chat</NavLink>
          <NavLink to="/admin">Admin</NavLink>
        </nav>
      </header>
      <Routes>
        <Route path="/" element={<Chat />} />
        <Route path="/admin" element={<Admin />} />
      </Routes>
    </div>
  );
}

ReactDOM.createRoot(document.getElementById("root")).render(
  <React.StrictMode>
    <BrowserRouter>
      <Layout />
    </BrowserRouter>
  </React.StrictMode>
);
