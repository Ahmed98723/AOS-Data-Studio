import React, { useState, useEffect } from 'react';
import './Dashboard.css';

const Dashboard = () => {
  const [currentView, setCurrentView] = useState('projects');
  const [projects, setProjects] = useState([]);
  const [connections, setConnections] = useState([]);
  const [jobs, setJobs] = useState([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);
  const [selectedProject, setSelectedProject] = useState(null);
  const [showNewProjectModal, setShowNewProjectModal] = useState(false);
  const [showNewJobModal, setShowNewJobModal] = useState(false);
  const [newProjectData, setNewProjectData] = useState({ name: '', description: '' });
  const [newJobData, setNewJobData] = useState({
    name: '',
    description: '',
    source_connection_id: '',
    target_connection_id: '',
    source_table: '',
    target_table: '',
  });

  const API_BASE = '/api';

  // Fetch data
  useEffect(() => {
    fetchProjects();
    fetchConnections();
  }, []);

  const fetchProjects = async () => {
    try {
      setLoading(true);
      const response = await fetch(`${API_BASE}/projects`);
      if (response.ok) {
        const data = await response.json();
        setProjects(data);
      }
    } catch (err) {
      setError('Failed to fetch projects');
    } finally {
      setLoading(false);
    }
  };

  const fetchConnections = async () => {
    try {
      const response = await fetch(`${API_BASE}/connections`);
      if (response.ok) {
        const data = await response.json();
        setConnections(data);
      }
    } catch (err) {
      console.error('Failed to fetch connections');
    }
  };

  const fetchProjectJobs = async (projectId) => {
    try {
      const response = await fetch(`${API_BASE}/projects/${projectId}/jobs`);
      if (response.ok) {
        const data = await response.json();
        setJobs(data);
      }
    } catch (err) {
      setError('Failed to fetch jobs');
    }
  };

  // Create handlers
  const handleCreateProject = async (e) => {
    e.preventDefault();
    try {
      const response = await fetch(`${API_BASE}/projects`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(newProjectData)
      });

      if (response.ok) {
        fetchProjects();
        setShowNewProjectModal(false);
        setNewProjectData({ name: '', description: '' });
      }
    } catch (err) {
      setError('Failed to create project');
    }
  };

  const handleCreateJob = async (e) => {
    e.preventDefault();
    try {
      const response = await fetch(`${API_BASE}/projects/${selectedProject.id}/jobs`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          ...newJobData,
          config: {
            source_table: newJobData.source_table,
            target_table: newJobData.target_table
          }
        })
      });

      if (response.ok) {
        fetchProjectJobs(selectedProject.id);
        setShowNewJobModal(false);
        setNewJobData({
          name: '',
          description: '',
          source_connection_id: '',
          target_connection_id: '',
          source_table: '',
          target_table: '',
        });
      }
    } catch (err) {
      setError('Failed to create job');
    }
  };

  const handleExecuteJob = async (jobId) => {
    try {
      setLoading(true);
      const response = await fetch(`${API_BASE}/jobs/${jobId}/execute`, {
        method: 'POST'
      });

      if (response.ok) {
        const data = await response.json();
        alert(`Job execution started. Log ID: ${data.log_id}`);
        fetchProjectJobs(selectedProject.id);
      }
    } catch (err) {
      setError('Failed to execute job');
    } finally {
      setLoading(false);
    }
  };

  const openProject = (project) => {
    setSelectedProject(project);
    setCurrentView('project-detail');
    fetchProjectJobs(project.id);
  };

  const goBack = () => {
    setCurrentView('projects');
    setSelectedProject(null);
    setJobs([]);
  };

  // Render views
  const renderProjectsList = () => (
    <div className="projects-view">
      <div className="view-header">
        <h2>Projects</h2>
        <button 
          className="btn btn-primary"
          onClick={() => setShowNewProjectModal(true)}
        >
          + New Project
        </button>
      </div>

      {projects.length === 0 ? (
        <div className="empty-state">
          <p>No projects yet. Create one to get started!</p>
        </div>
      ) : (
        <div className="projects-grid">
          {projects.map(project => (
            <div 
              key={project.id} 
              className="project-card"
              onClick={() => openProject(project)}
            >
              <div className="card-header">
                <h3>{project.name}</h3>
                <span className={`status-badge ${project.status}`}>{project.status}</span>
              </div>
              <p className="card-description">{project.description}</p>
              <div className="card-meta">
                <span>Jobs: {project.job_count}</span>
                <span>v{project.version}</span>
              </div>
              <small className="card-date">
                Created: {new Date(project.created_at).toLocaleDateString()}
              </small>
            </div>
          ))}
        </div>
      )}

      {/* New Project Modal */}
      {showNewProjectModal && (
        <div className="modal-overlay" onClick={() => setShowNewProjectModal(false)}>
          <div className="modal-content" onClick={e => e.stopPropagation()}>
            <h3>Create New Project</h3>
            <form onSubmit={handleCreateProject}>
              <div className="form-group">
                <label>Project Name *</label>
                <input
                  type="text"
                  value={newProjectData.name}
                  onChange={e => setNewProjectData({...newProjectData, name: e.target.value})}
                  placeholder="e.g., Sales Data ETL"
                  required
                />
              </div>
              <div className="form-group">
                <label>Description</label>
                <textarea
                  value={newProjectData.description}
                  onChange={e => setNewProjectData({...newProjectData, description: e.target.value})}
                  placeholder="Project description..."
                  rows="4"
                />
              </div>
              <div className="form-buttons">
                <button type="button" className="btn btn-secondary" onClick={() => setShowNewProjectModal(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary">
                  Create Project
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );

  const renderProjectDetail = () => (
    <div className="project-detail-view">
      <div className="view-header">
        <button className="btn btn-secondary" onClick={goBack}>← Back</button>
        <h2>{selectedProject?.name}</h2>
        <button 
          className="btn btn-primary"
          onClick={() => setShowNewJobModal(true)}
        >
          + New Job
        </button>
      </div>

      <div className="project-info">
        <div className="info-card">
          <h4>Project Information</h4>
          <p><strong>Status:</strong> {selectedProject?.status}</p>
          <p><strong>Version:</strong> {selectedProject?.version}</p>
          <p><strong>Jobs:</strong> {jobs.length}</p>
          <p><strong>Created:</strong> {new Date(selectedProject?.created_at).toLocaleString()}</p>
        </div>
      </div>

      {jobs.length === 0 ? (
        <div className="empty-state">
          <p>No jobs in this project. Create one to get started!</p>
        </div>
      ) : (
        <div className="jobs-table">
          <table>
            <thead>
              <tr>
                <th>Job Name</th>
                <th>Type</th>
                <th>Status</th>
                <th>Created</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {jobs.map(job => (
                <tr key={job.id}>
                  <td>{job.name}</td>
                  <td>{job.job_type || 'ETL'}</td>
                  <td><span className={`status ${job.status}`}>{job.status}</span></td>
                  <td>{new Date(job.created_at).toLocaleDateString()}</td>
                  <td>
                    <button 
                      className="btn btn-sm btn-primary"
                      onClick={() => handleExecuteJob(job.id)}
                      disabled={loading}
                    >
                      Run
                    </button>
                    <button className="btn btn-sm btn-secondary">Edit</button>
                    <button className="btn btn-sm btn-danger">Delete</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* New Job Modal */}
      {showNewJobModal && (
        <div className="modal-overlay" onClick={() => setShowNewJobModal(false)}>
          <div className="modal-content" onClick={e => e.stopPropagation()}>
            <h3>Create New Job</h3>
            <form onSubmit={handleCreateJob}>
              <div className="form-group">
                <label>Job Name *</label>
                <input
                  type="text"
                  value={newJobData.name}
                  onChange={e => setNewJobData({...newJobData, name: e.target.value})}
                  placeholder="e.g., Daily Sales Load"
                  required
                />
              </div>
              <div className="form-group">
                <label>Source Connection *</label>
                <select
                  value={newJobData.source_connection_id}
                  onChange={e => setNewJobData({...newJobData, source_connection_id: e.target.value})}
                  required
                >
                  <option value="">Select source...</option>
                  {connections.map(conn => (
                    <option key={conn.id} value={conn.id}>
                      {conn.name} ({conn.db_type})
                    </option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label>Source Table *</label>
                <input
                  type="text"
                  value={newJobData.source_table}
                  onChange={e => setNewJobData({...newJobData, source_table: e.target.value})}
                  placeholder="e.g., sales_orders"
                  required
                />
              </div>
              <div className="form-group">
                <label>Target Connection *</label>
                <select
                  value={newJobData.target_connection_id}
                  onChange={e => setNewJobData({...newJobData, target_connection_id: e.target.value})}
                  required
                >
                  <option value="">Select target...</option>
                  {connections.map(conn => (
                    <option key={conn.id} value={conn.id}>
                      {conn.name} ({conn.db_type})
                    </option>
                  ))}
                </select>
              </div>
              <div className="form-group">
                <label>Target Table *</label>
                <input
                  type="text"
                  value={newJobData.target_table}
                  onChange={e => setNewJobData({...newJobData, target_table: e.target.value})}
                  placeholder="e.g., dw_sales_orders"
                  required
                />
              </div>
              <div className="form-buttons">
                <button type="button" className="btn btn-secondary" onClick={() => setShowNewJobModal(false)}>
                  Cancel
                </button>
                <button type="submit" className="btn btn-primary">
                  Create Job
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );

  return (
    <div className="dashboard-container">
      <aside className="sidebar">
        <div className="sidebar-header">
          <h1>AOS Studio</h1>
        </div>
        <nav className="sidebar-nav">
          <button 
            className={`nav-item ${currentView === 'projects' ? 'active' : ''}`}
            onClick={() => setCurrentView('projects')}
          >
            📁 Projects
          </button>
          <button 
            className={`nav-item ${currentView === 'connections' ? 'active' : ''}`}
            onClick={() => setCurrentView('connections')}
          >
            🔗 Connections
          </button>
          <button 
            className={`nav-item ${currentView === 'monitoring' ? 'active' : ''}`}
            onClick={() => setCurrentView('monitoring')}
          >
            📊 Monitoring
          </button>
          <button 
            className={`nav-item ${currentView === 'settings' ? 'active' : ''}`}
            onClick={() => setCurrentView('settings')}
          >
            ⚙️ Settings
          </button>
        </nav>
      </aside>

      <main className="main-content">
        {error && <div className="error-banner">{error}</div>}
        {loading && <div className="loading-spinner">Loading...</div>}

        {currentView === 'projects' && renderProjectsList()}
        {currentView === 'project-detail' && renderProjectDetail()}
      </main>
    </div>
  );
};

export default Dashboard;
