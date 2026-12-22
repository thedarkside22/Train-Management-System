import { createContext, useContext, useState, useEffect } from 'react';
import { API_BASE_URL } from '../config/api';
import { SESSION_EXPIRED_EVENT } from '../services/api';

const AuthContext = createContext(null);

const USE_MOCK = false;

const MOCK_USERS = [
    { email: 'nawaf@test.com', password: '123456', name: 'Nawaf' },
    { email: 'admin@test.com', password: 'admin123', name: 'Admin' },
];

function readStoredUser() {
    const storedUser = localStorage.getItem('user');
    if (!storedUser) return null;
    try {
        return JSON.parse(storedUser);
    } catch {
        localStorage.removeItem('user');
        return null;
    }
}

export function AuthProvider({ children }) {

    const [user, setUser] = useState(readStoredUser);
    const [mockUsers, setMockUsers] = useState(MOCK_USERS);

    // apiFetch fires this when the backend rejects an expired token; clearing
    // the user makes the route guards redirect to /login.
    useEffect(() => {
        const handleExpired = () => setUser(null);
        window.addEventListener(SESSION_EXPIRED_EVENT, handleExpired);
        return () => window.removeEventListener(SESSION_EXPIRED_EVENT, handleExpired);
    }, []);

    const login = async (username, password) => {

        if (USE_MOCK) {
            await new Promise((r) => setTimeout(r, 500));

            const found = mockUsers.find(
                (u) => u.email === username && u.password === password
            );

            if (!found) throw new Error('Invalid username or password');

            const userData = { email: found.email, name: found.name, token: 'mock-token' };
            localStorage.setItem('user', JSON.stringify(userData));
            setUser(userData);
            return userData;
        }

        const formData = new URLSearchParams();
        formData.append('username', username);
        formData.append('password', password);

        const response = await fetch(`${API_BASE_URL}/auth/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
            body: formData,
        });

        if (!response.ok) {
            const errorData = await response.json().catch(() => null);
            throw new Error(errorData?.detail || 'Invalid username or password');
        }

        const data = await response.json();
        const userData = {
            token: data.access_token,
            user_id: data.user_id,
            username: data.username,
            role: data.role,
        };
        localStorage.setItem('user', JSON.stringify(userData));
        setUser(userData);
        return userData;
    };

    const register = async (username, name, email, password) => {

        if (USE_MOCK) {
            await new Promise((r) => setTimeout(r, 500));

            if (mockUsers.find((u) => u.email === email)) {
                throw new Error('An account with this email already exists');
            }

            setMockUsers((prev) => [...prev, { email, password, name }]);

            const userData = { email, name, username, token: 'mock-token' };
            localStorage.setItem('user', JSON.stringify(userData));
            setUser(userData);
            return userData;
        }

        const response = await fetch(`${API_BASE_URL}/auth/register`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                username,
                email,
                password,
                full_name: name,
            }),
        });

        if (!response.ok) {
            const errorData = await response.json().catch(() => null);
            throw new Error(errorData?.detail || errorData?.message || 'Registration failed');
        }

        const data = await response.json();
        return data;
    };

    const logout = () => {
        localStorage.removeItem('user');
        setUser(null);
    };

    const value = {
        user,
        isAuthenticated: !!user,
        // The stored session is read synchronously, so there is no loading phase.
        loading: false,
        login,
        register,
        logout,
    };

    return (
        <AuthContext.Provider value={value}>
            {children}
        </AuthContext.Provider>
    );
}

// eslint-disable-next-line react-refresh/only-export-components -- hook lives with its provider; only affects dev hot reload
export function useAuth() {
    const context = useContext(AuthContext);
    if (!context) {
        throw new Error('useAuth must be used within an AuthProvider');
    }
    return context;
}

export default AuthContext;
